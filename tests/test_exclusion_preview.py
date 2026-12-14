"""Servicio de previsualización asíncrona de exclusiones (AUD-001 1B.3B)."""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from gipler import exclusion_preview as preview_service
from gipler.exclusion_preview import (
    STALE_ACTIVE_PROFILE,
    STALE_CONFIGURATION,
    STALE_INVENTORY,
    STALE_PATTERNS,
    ExclusionPreviewRequest,
    PreviewErrorCode,
    PreviewValidity,
    build_exclusion_preview,
    revalidate_exclusion_preview,
)
from gipler.profile_analysis import analyze_profile
from gipler.profile import (
    MAX_SCHEMA,
    ProfileError,
    Source,
    capture_profile_configuration_hashes,
    create_profile,
    exclusions_path,
    load_profile,
    profile_path,
    save_profile,
)


class ExclusionPreviewServiceTests(unittest.TestCase):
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

    def _profile(self, name="Perfil", patterns=None, sources=None):
        profile = create_profile(name, self.work, root=self.root)
        if patterns is not None:
            profile.exclusions = list(patterns)
        if sources:
            profile.sources.extend(sources)
        save_profile(profile, self.root)
        return load_profile(profile.id, self.root)

    def _request(self, profile, *, hashes=None, current=None, target=2, root=None):
        return ExclusionPreviewRequest(
            profile=profile,
            expected_hashes=(
                capture_profile_configuration_hashes(profile.id, self.root)
                if hashes is None
                else hashes
            ),
            current_semantics=current,
            target_semantics=target,
            root=self.root if root is None else root,
        )

    def _preview(self, profile, **kwargs):
        return build_exclusion_preview(self._request(profile, **kwargs))

    def test_valid_preview_without_changes_is_confirmable(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["missing"])
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.VALID)
        self.assertTrue(result.confirmable)
        self.assertEqual(result.total_changes, 0)
        self.assertEqual(result.current_semantics, 1)
        self.assertEqual(result.target_semantics, 2)
        self.assertEqual(result.profile_schema, 1)
        self.assertIn("keep.txt", result.paths)
        self.assertIsNotNone(result.preview)
        self.assertEqual(result.timings.total_seconds >= 0, True)

    def test_new_exclusions_are_reported(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["dir/"])
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.VALID)
        self.assertIn("other/dir/file.txt", result.newly_excluded)
        self.assertGreaterEqual(result.newly_excluded_count, 1)
        self.assertIn("dir/", result.ambiguous_patterns)

    def test_new_inclusions_are_reported(self):
        self._write("x/dir/file.txt")
        profile = self._profile(patterns=["dir/file.txt"])
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.VALID)
        self.assertIn("x/dir/file.txt", result.newly_included)
        self.assertGreaterEqual(result.newly_included_count, 1)
        self.assertIn("dir/file.txt", result.ambiguous_patterns)

    def test_invalid_target_patterns_are_reported_and_block_confirmation(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.VALID)
        self.assertEqual(len(result.invalid_patterns), 1)
        self.assertFalse(result.confirmable)
        self.assertTrue(any("no son válidos" in text for text in result.warnings))

    def test_ambiguous_patterns_do_not_block_by_themselves(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["dir"])
        result = self._preview(profile)

        self.assertTrue(result.ambiguous_patterns)
        self.assertTrue(result.confirmable)
        self.assertIn("other/dir/file.txt", result.newly_excluded)

    def test_empty_inventory_is_valid_with_warning(self):
        profile = self._profile()
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.EMPTY)
        self.assertTrue(result.empty_inventory)
        self.assertTrue(result.confirmable)
        self.assertEqual(result.paths, ())
        self.assertTrue(any("no contiene rutas" in text for text in result.warnings))

    def test_missing_workspace_is_an_explicit_error(self):
        profile = self._profile()
        shutil.rmtree(self.work)
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.ERROR)
        self.assertEqual(result.error_code, PreviewErrorCode.WORKSPACE_MISSING)
        self.assertFalse(result.confirmable)
        self.assertIsNone(result.preview)

    def test_analysis_error_is_an_explicit_error(self):
        profile = self._profile()
        with patch.object(
            preview_service,
            "analyze_profile",
            side_effect=RuntimeError("fallo simulado"),
        ):
            result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.ERROR)
        self.assertEqual(result.error_code, PreviewErrorCode.ANALYSIS_ERROR)
        self.assertIn("fallo simulado", result.error_message)
        self.assertFalse(result.confirmable)

    def test_configuration_read_error_is_explicit(self):
        profile = self._profile()
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        os.unlink(profile_path(profile.id, self.root))
        result = self._preview(profile, hashes=hashes)

        self.assertEqual(result.validity, PreviewValidity.ERROR)
        self.assertEqual(result.error_code, PreviewErrorCode.CONFIGURATION_ERROR)
        self.assertFalse(result.confirmable)

    def test_pending_transaction_is_not_recovered_by_preview(self):
        self._write("keep.txt")
        profile = self._profile()
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        journal = os.path.join(self.root, profile.id, ".transaction.json")
        with open(journal, "wb") as file:
            file.write(b"{}")
        result = self._preview(profile, hashes=hashes)

        self.assertEqual(result.validity, PreviewValidity.ERROR)
        self.assertEqual(result.error_code, PreviewErrorCode.CONFIGURATION_ERROR)
        self.assertTrue(os.path.isfile(journal))
        with open(journal, "rb") as file:
            self.assertEqual(file.read(), b"{}")

    def test_proposed_patterns_are_evaluated_without_persisting(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["/absolute"])
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        request = ExclusionPreviewRequest(
            profile=profile,
            expected_hashes=hashes,
            root=self.root,
            proposed_patterns=("dir/",),
        )

        result = build_exclusion_preview(request)

        self.assertEqual(result.validity, PreviewValidity.VALID)
        self.assertEqual(result.patterns, ("dir/",))
        self.assertEqual(result.original_patterns, ("/absolute",))
        self.assertEqual(result.invalid_patterns, ())
        self.assertIn("other/dir/file.txt", result.newly_excluded)
        self.assertEqual(load_profile(profile.id, self.root).exclusions, ["/absolute"])
        revalidated = revalidate_exclusion_preview(
            result, profile=profile, root=self.root
        )
        self.assertTrue(revalidated.valid)

    def test_invalid_proposed_pattern_for_current_semantics_is_rejected(self):
        self._write("keep.txt")
        profile = self._profile()
        request = ExclusionPreviewRequest(
            profile=profile,
            expected_hashes=capture_profile_configuration_hashes(
                profile.id, self.root
            ),
            root=self.root,
            proposed_patterns=("",),
        )

        result = build_exclusion_preview(request)

        self.assertEqual(result.validity, PreviewValidity.ERROR)
        self.assertEqual(result.error_code, PreviewErrorCode.INVALID_REQUEST)
        self.assertEqual(load_profile(profile.id, self.root).exclusions, [])

    def test_invalid_profile_is_an_explicit_error(self):
        profile = self._profile()
        profile.exclusion_semantics = 2
        profile.profile_schema = 1
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.ERROR)
        self.assertEqual(result.error_code, PreviewErrorCode.PROFILE_INVALID)

    def _preview_with_after_analysis(self, profile, action):
        real_analyze = preview_service.analyze_profile

        def wrapper(target, *, inventory=None):
            analysis = real_analyze(target, inventory=inventory)
            action()
            return analysis

        with patch.object(preview_service, "analyze_profile", side_effect=wrapper):
            return self._preview(profile)

    def test_profile_modified_during_analysis_is_stale(self):
        self._write("keep.txt")
        profile = self._profile()

        def modify():
            with open(profile_path(profile.id, self.root), "ab") as file:
                file.write(b"\n# modified during analysis\n")

        result = self._preview_with_after_analysis(profile, modify)

        self.assertEqual(result.validity, PreviewValidity.STALE)
        self.assertIn(STALE_CONFIGURATION, result.stale_reasons)
        self.assertFalse(result.confirmable)
        self.assertIsNotNone(result.preview)

    def test_exclusions_modified_during_analysis_is_stale(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["one"])

        def modify():
            with open(exclusions_path(profile.id, self.root), "ab") as file:
                file.write(b"\n# modified during analysis\n")

        result = self._preview_with_after_analysis(profile, modify)

        self.assertEqual(result.validity, PreviewValidity.STALE)
        self.assertIn(STALE_CONFIGURATION, result.stale_reasons)
        self.assertFalse(result.confirmable)

    def test_filesystem_modified_during_analysis_is_stale(self):
        self._write("keep.txt")
        profile = self._profile()

        def modify():
            self._write("appeared-during-analysis.txt")

        result = self._preview_with_after_analysis(profile, modify)

        self.assertEqual(result.validity, PreviewValidity.STALE)
        self.assertIn(STALE_INVENTORY, result.stale_reasons)
        self.assertFalse(result.confirmable)

    def test_expected_hash_mismatch_is_stale_before_analysis(self):
        self._write("keep.txt")
        profile = self._profile()
        old_hashes = capture_profile_configuration_hashes(
            profile.id, self.root
        )
        changed = load_profile(profile.id, self.root)
        changed.name = "Nombre nuevo"
        save_profile(changed, self.root)

        result = self._preview(profile, hashes=old_hashes)

        self.assertEqual(result.validity, PreviewValidity.STALE)
        self.assertIn(STALE_CONFIGURATION, result.stale_reasons)
        self.assertIsNone(result.preview)
        self.assertFalse(result.confirmable)

    def test_in_memory_pattern_change_is_stale(self):
        self._write("keep.txt")
        profile = self._profile()
        hashes = capture_profile_configuration_hashes(profile.id, self.root)
        profile.exclusions = ["changed-in-memory"]
        result = self._preview(profile, hashes=hashes)

        self.assertEqual(result.validity, PreviewValidity.STALE)
        self.assertIn(STALE_CONFIGURATION, result.stale_reasons)
        self.assertIsNone(result.preview)

    def test_revalidation_detects_active_and_profile_changes(self):
        self._write("keep.txt")
        profile = self._profile()
        result = self._preview(profile)
        self.assertTrue(result.confirmable)

        changed_active = revalidate_exclusion_preview(
            result, active_profile_id="otro-perfil", root=self.root
        )
        self.assertFalse(changed_active.valid)
        self.assertIn(STALE_ACTIVE_PROFILE, changed_active.stale_reasons)

        changed_profile = load_profile(profile.id, self.root)
        changed_profile.name = "Otro nombre"
        changed_profile.exclusions = ["otro"]
        profile_changed = revalidate_exclusion_preview(
            result, profile=changed_profile, root=self.root
        )
        self.assertFalse(profile_changed.valid)
        self.assertIn(STALE_PATTERNS, profile_changed.stale_reasons)

    def test_revalidation_detects_configuration_changes(self):
        self._write("keep.txt")
        profile = self._profile()
        result = self._preview(profile)
        with open(profile_path(profile.id, self.root), "ab") as file:
            file.write(b"\n# changed after preview\n")
        revalidated = revalidate_exclusion_preview(result, root=self.root)
        self.assertFalse(revalidated.valid)
        self.assertIn(STALE_CONFIGURATION, revalidated.stale_reasons)

    def test_revalidation_detects_inventory_changes(self):
        self._write("keep.txt")
        profile = self._profile()
        result = self._preview(profile)
        self.assertTrue(result.confirmable)
        self._write("later.txt")
        revalidated = revalidate_exclusion_preview(result, root=self.root)
        self.assertFalse(revalidated.valid)
        self.assertIn(STALE_INVENTORY, revalidated.stale_reasons)

    def test_cancellation_returns_cancelled_without_changes(self):
        self._write("keep.txt")
        profile = self._profile()

        calls = {"count": 0}

        def cancel():
            calls["count"] += 1
            return calls["count"] >= 2

        result = build_exclusion_preview(
            self._request(profile), cancel_requested=cancel
        )

        self.assertEqual(result.validity, PreviewValidity.CANCELLED)
        self.assertFalse(result.confirmable)
        self.assertIsNone(result.preview)
        self.assertEqual(load_profile(profile.id, self.root).exclusion_semantics, 1)

        retried = self._preview(profile)
        self.assertEqual(retried.validity, PreviewValidity.VALID)

    def test_simultaneous_requests_for_same_profile_are_rejected(self):
        self._write("keep.txt")
        profile = self._profile()
        request = self._request(profile)
        started = threading.Event()
        release = threading.Event()
        first: list = []
        real_analyze = preview_service.analyze_profile

        def blocked_analysis(target, *, inventory=None):
            started.set()
            release.wait(5)
            return real_analyze(target, inventory=inventory)

        def run_first():
            first.append(build_exclusion_preview(request))

        with patch.object(
            preview_service, "analyze_profile", side_effect=blocked_analysis
        ):
            thread = threading.Thread(target=run_first)
            thread.start()
            self.assertTrue(started.wait(5))
            second = build_exclusion_preview(request)
            release.set()
            thread.join(10)

        self.assertFalse(thread.is_alive())
        self.assertEqual(len(first), 1)
        self.assertEqual(second.validity, PreviewValidity.ERROR)
        self.assertEqual(second.error_code, PreviewErrorCode.ALREADY_RUNNING)
        self.assertEqual(first[0].validity, PreviewValidity.VALID)

    def test_preview_does_not_write_workspace_or_configuration(self):
        self._write("keep.txt", b"content")
        profile = self._profile(patterns=["keep.txt"])
        request = self._request(profile)
        before_files = {}
        for current, _dirs, names in os.walk(self.work):
            for name in names:
                path = os.path.join(current, name)
                with open(path, "rb") as file:
                    before_files[path] = (
                        file.read(),
                        os.stat(path).st_mtime_ns,
                    )
        with open(profile_path(profile.id, self.root), "rb") as file:
            profile_before = file.read()
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            exclusions_before = file.read()

        with patch(
            "gipler.profile.migrate_profile_exclusions",
            side_effect=AssertionError("la previsualización no debe migrar"),
        ), patch(
            "gipler.profile.save_profile",
            side_effect=AssertionError("la previsualización no debe guardar"),
        ):
            result = build_exclusion_preview(request)

        self.assertIn(result.validity, (PreviewValidity.VALID, PreviewValidity.EMPTY))
        after_files = {}
        for current, _dirs, names in os.walk(self.work):
            for name in names:
                path = os.path.join(current, name)
                with open(path, "rb") as file:
                    after_files[path] = (
                        file.read(),
                        os.stat(path).st_mtime_ns,
                    )
        self.assertEqual(after_files, before_files)
        with open(profile_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), profile_before)
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), exclusions_before)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.exclusion_semantics, 1)
        self.assertEqual(loaded.profile_schema, 1)
        with open(exclusions_path(profile.id, self.root), encoding="utf-8") as file:
            self.assertNotIn("semantics = 2", file.read())

    def test_scopes_are_deduplicated_and_missing_scopes_are_reported(self):
        self._write("shared.txt")
        reference = os.path.join(self.tmp.name, "reference")
        os.makedirs(reference)
        with open(os.path.join(reference, "shared.txt"), "wb") as file:
            file.write(b"x")
        missing = os.path.join(self.tmp.name, "missing-reference")
        source = Source(
            id="src_ref_preview",
            name="Referencia",
            root=reference,
        )
        missing_source = Source(
            id="src_missing_preview",
            name="Ausente",
            root=missing,
        )
        profile = self._profile(sources=[source, missing_source])
        result = self._preview(profile)

        self.assertEqual(result.validity, PreviewValidity.VALID)
        self.assertEqual(result.paths.count("shared.txt"), 1)
        self.assertGreaterEqual(result.duplicate_path_count, 1)
        kinds = {scope.kind for scope in result.scopes}
        self.assertEqual(kinds, {"workspace", "reference"})
        self.assertTrue(any("procedencia" in text for text in result.warnings))
        self.assertTrue(any("no disponible" in text for text in result.warnings))

    def test_git_directories_are_excluded_from_preview_and_analysis_scopes(self):
        reference = os.path.join(self.tmp.name, "git-reference")
        destination = os.path.join(self.tmp.name, "git-destination")
        for path in (self.work, reference, destination):
            os.makedirs(os.path.join(path, ".git"), exist_ok=True)
            with open(os.path.join(path, ".git", "config"), "wb") as file:
                file.write(b"git-internal")
        self._write("keep.txt")
        profile = self._profile(
            sources=[
                Source(
                    id="src_git_preview",
                    name="Git",
                    root=reference,
                    acts_as_destination=True,
                    sync_destination=destination,
                    sync_enabled=True,
                )
            ]
        )

        result = self._preview(profile)
        analysis = analyze_profile(profile)
        analysis_paths = {entry.path for entry in analysis.entries}
        analysis_paths.update(entry.path for entry in analysis.excluded_entries)
        for entries in analysis.source_entries.values():
            analysis_paths.update(entry.path for entry in entries)

        self.assertTrue(
            os.path.isfile(os.path.join(self.work, ".git", "config"))
        )
        self.assertFalse(
            any(".git" in path.split("/") for path in result.paths)
        )
        self.assertFalse(
            any(".git" in path.split("/") for path in analysis_paths)
        )
        self.assertNotIn(".git/config", result.paths)
        self.assertNotIn(".git/config", analysis_paths)

        with open(os.path.join(self.work, ".git", "index"), "wb") as file:
            file.write(b"new-index")
        with open(os.path.join(reference, ".git", "config"), "ab") as file:
            file.write(b"-changed")
        with open(os.path.join(destination, ".git", "HEAD"), "wb") as file:
            file.write(b"new-head")
        revalidated = revalidate_exclusion_preview(
            result, profile=profile, root=self.root
        )
        self.assertTrue(revalidated.valid)
        self.assertEqual(revalidated.stale_reasons, ())

    def test_large_inventories_measure_all_phases(self):
        sizes = (1000, 10000, 30000)
        for size in sizes:
            with self.subTest(size=size):
                work = os.path.join(self.tmp.name, f"work-{size}")
                os.makedirs(work)
                for index in range(size):
                    path = os.path.join(work, f"f{index:05d}.txt")
                    with open(path, "wb"):
                        pass
                profile = create_profile(
                    f"Perf {size}", work, root=self.root
                )
                profile = load_profile(profile.id, self.root)
                result = self._preview(profile)
                self.assertIn(
                    result.validity,
                    (PreviewValidity.VALID, PreviewValidity.EMPTY),
                )
                self.assertGreaterEqual(result.inventory_path_count, size)
                self.assertGreaterEqual(result.timings.inventory_seconds, 0)
                self.assertGreaterEqual(result.timings.analysis_seconds, 0)
                self.assertGreaterEqual(result.timings.paths_seconds, 0)
                self.assertGreaterEqual(result.timings.preview_seconds, 0)
                self.assertGreaterEqual(result.timings.verification_seconds, 0)
                self.assertGreaterEqual(
                    result.timings.total_seconds,
                    result.timings.preview_seconds,
                )
                print(
                    f"preview perf {size}: "
                    f"inventory={result.timings.inventory_seconds:.4f}s "
                    f"analysis={result.timings.analysis_seconds:.4f}s "
                    f"paths={result.timings.paths_seconds:.4f}s "
                    f"preview={result.timings.preview_seconds:.4f}s "
                    f"verification={result.timings.verification_seconds:.4f}s "
                    f"total={result.timings.total_seconds:.4f}s"
                )


if __name__ == "__main__":
    unittest.main()
