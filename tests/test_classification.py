"""Clasificación común AUD-002, etapa 1 (sin UI)."""
from __future__ import annotations

import os
import tempfile
import unittest

from gipler.classification import (
    ClassifiedFile,
    HomeView,
    build_home_classifications,
    row_incidence_codes,
    row_presence,
    row_warning_codes,
    view_counts,
)
from gipler.profile import Source, create_profile, load_profile, save_profile
from gipler.profile_analysis import analyze_profile
from gipler.report import Row


class ClassificationProjectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        self.reference = os.path.join(self.tmp.name, "reference")
        os.makedirs(self.work)
        os.makedirs(self.reference)
        self._write(self.work, "both.txt", "same")
        self._write(self.reference, "both.txt", "same")
        self._write(self.work, "master-only.txt", "master")
        self._write(self.work, "excluded.txt", "excluded")
        self._write(self.work, "unknown.tsv", "unknown")
        self._write(self.reference, "ref-only.png", "png")
        profile = create_profile("Clasificación", self.work, root=self.root)
        profile.exclusions = ["excluded.txt"]
        profile.sources = [
            Source(
                id="src_ref_class",
                name="Referencia",
                root=self.reference,
                acts_as_destination=True,
                sync_enabled=True,
                sync_destination=self.reference,
            )
        ]
        save_profile(profile, self.root)
        self.profile = load_profile(profile.id, self.root)
        self.analysis = analyze_profile(self.profile)
        self.source_id = "src_ref_class"

    @staticmethod
    def _write(root, relative, content):
        path = os.path.join(root, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(content)

    def _by_path(self):
        return {
            item.path: item
            for item in build_home_classifications(
                self.analysis, self.source_id
            )
        }

    def test_build_projects_master_and_reference_universes(self):
        items = self._by_path()
        self.assertEqual(
            set(items),
            {
                "both.txt",
                "master-only.txt",
                "unknown.tsv",
                "excluded.txt",
                "ref-only.png",
            },
        )
        both = items["both.txt"]
        self.assertTrue(both.present_in_master)
        self.assertTrue(both.present_in_reference)
        self.assertEqual(both.comparison, "identical")
        self.assertFalse(both.matches(HomeView.RELEVANT))

        master_only = items["master-only.txt"]
        self.assertTrue(master_only.present_in_master)
        self.assertFalse(master_only.present_in_reference)
        self.assertEqual(master_only.comparison, "n/a")
        self.assertFalse(master_only.matches(HomeView.RELEVANT))
        self.assertTrue(master_only.matches(HomeView.MISSING_IN_REFERENCE))
        self.assertTrue(master_only.matches(HomeView.INDETERMINATE))

        unknown = items["unknown.tsv"]
        self.assertTrue(unknown.present_in_master)
        self.assertFalse(unknown.present_in_reference)
        self.assertEqual(unknown.comparison, "n/a")
        self.assertFalse(unknown.matches(HomeView.RELEVANT))
        self.assertTrue(unknown.matches(HomeView.MISSING_IN_REFERENCE))
        self.assertTrue(unknown.matches(HomeView.INDETERMINATE))

        excluded = items["excluded.txt"]
        self.assertTrue(excluded.excluded)
        self.assertFalse(excluded.matches(HomeView.RELEVANT))
        self.assertFalse(excluded.matches(HomeView.MISSING_IN_REFERENCE))
        self.assertTrue(excluded.matches(HomeView.EXCLUDED))
        self.assertTrue(excluded.matches(HomeView.ALL))

        ref_only = items["ref-only.png"]
        self.assertFalse(ref_only.present_in_master)
        self.assertTrue(ref_only.present_in_reference)
        self.assertEqual(ref_only.comparison, "missing_in_dev")
        self.assertTrue(ref_only.matches(HomeView.RELEVANT))
        self.assertTrue(ref_only.matches(HomeView.MISSING_IN_MASTER))

    def test_view_counts_match_exact_view_membership(self):
        items = build_home_classifications(self.analysis, self.source_id)
        counts = view_counts(items)
        for view in HomeView:
            expected = sum(1 for item in items if item.matches(view))
            self.assertEqual(counts[view], expected, view)
        self.assertEqual(counts[HomeView.RELEVANT], 1)
        self.assertEqual(counts[HomeView.MISSING_IN_MASTER], 1)
        self.assertEqual(counts[HomeView.MISSING_IN_REFERENCE], 2)
        self.assertEqual(counts[HomeView.EXCLUDED], 1)
        self.assertEqual(counts[HomeView.INDETERMINATE], 2)
        self.assertEqual(counts[HomeView.ALL], 5)

    def test_relevant_view_is_selective_union(self):
        def classified(path, comparison, **kwargs):
            return ClassifiedFile(
                source_id="src_ref_class",
                path=path,
                present_in_master=kwargs.pop("present_in_master", True),
                present_in_reference=kwargs.pop(
                    "present_in_reference", False
                ),
                comparison=comparison,
                **kwargs,
            )

        assert classified("new", "new_in_dev").matches(HomeView.RELEVANT)
        assert classified("missing", "missing_in_dev").matches(
            HomeView.RELEVANT
        )
        assert classified("modified", "modified_in_dev").matches(
            HomeView.RELEVANT
        )
        assert classified(
            "conflict", "not_comparable", incidences=("type_conflict",)
        ).matches(HomeView.RELEVANT)
        assert not classified(
            "not-comparable", "not_comparable",
            incidences=("NOT_COMPARABLE",),
        ).matches(HomeView.RELEVANT)
        assert classified(
            "not-comparable-evidence", "not_comparable",
            incidences=("HASH_UNAVAILABLE",),
        ).matches(HomeView.RELEVANT)
        assert not classified("identical", "identical").matches(
            HomeView.RELEVANT
        )
        assert classified(
            "identical-warning", "identical", warnings=("tracked_modified",)
        ).matches(HomeView.RELEVANT)
        assert classified(
            "identical-incidence", "identical", incidences=("ambiguous",)
        ).matches(HomeView.RELEVANT)
        assert not classified(
            "identical-blocked", "identical", copy_blockers=("shared_file",)
        ).matches(HomeView.RELEVANT)
        assert not classified(
            "identical-technical", "identical", relevant=True
        ).matches(HomeView.RELEVANT)
        assert not classified(
            "identical-permissions", "identical",
            relevant=True, incidences=(), warnings=(),
        ).matches(HomeView.RELEVANT)
        assert not classified("ordinary", "n/a").matches(HomeView.RELEVANT)
        assert not classified(
            "excluded", "modified_in_dev", excluded=True
        ).matches(HomeView.RELEVANT)
        assert not classified(
            "dir", "new_in_dev", kind="directory"
        ).matches(HomeView.RELEVANT)
        assert classified(
            "dir-incident", "identical", kind="directory",
            incidences=("type_conflict",),
        ).matches(HomeView.RELEVANT)

    def test_warning_incidence_and_copy_block_are_independent(self):
        warning_row = Row(
            "warn.txt",
            "Referencia",
            "src_ref_class",
            "new_in_dev",
            "tracked_modified",
            ["shared_file"],
            copy_blockers=("shared_file",),
            copy_status="bloqueada",
            selection_key=("src_ref_class", "warn.txt"),
            meta_a=None,
            meta_b=None,
        )
        item = ClassifiedFile(
            source_id="src_ref_class",
            path="warn.txt",
            present_in_master=True,
            present_in_reference=False,
            comparison="new_in_dev",
            warnings=row_warning_codes(warning_row),
            incidences=row_incidence_codes(warning_row),
            copy_blockers=warning_row.copy_blockers,
            copy_status=warning_row.copy_status,
            row=warning_row,
        )
        self.assertTrue(item.matches(HomeView.WARNINGS))
        self.assertTrue(item.matches(HomeView.INCIDENCES))
        self.assertTrue(item.matches(HomeView.COPY_BLOCKED))
        self.assertTrue(item.matches(HomeView.RELEVANT))
        self.assertTrue(item.matches(HomeView.MISSING_IN_REFERENCE))

        incidence_only = ClassifiedFile(
            source_id="src_ref_class",
            path="incident.txt",
            present_in_master=True,
            present_in_reference=True,
            comparison="identical",
            incidences=("ambiguous",),
        )
        self.assertFalse(incidence_only.matches(HomeView.WARNINGS))
        self.assertTrue(incidence_only.matches(HomeView.INCIDENCES))
        self.assertFalse(incidence_only.matches(HomeView.COPY_BLOCKED))

        blocker_only = ClassifiedFile(
            source_id="src_ref_class",
            path="blocked.txt",
            present_in_master=False,
            present_in_reference=True,
            comparison="missing_in_dev",
            copy_blockers=("missing_in_dev",),
        )
        self.assertFalse(blocker_only.matches(HomeView.WARNINGS))
        self.assertFalse(blocker_only.matches(HomeView.INCIDENCES))
        self.assertTrue(blocker_only.matches(HomeView.COPY_BLOCKED))

    def test_row_presence_uses_comparison_then_metadata(self):
        cases = (
            ("new_in_dev", True, False),
            ("modified_in_dev", True, True),
            ("identical", True, True),
            ("missing_in_dev", False, True),
            ("not_comparable", True, True),
        )
        for axis, master, reference in cases:
            with self.subTest(axis=axis):
                row = Row("f", "r", "src", axis, "n/a", [])
                self.assertEqual(row_presence(row), (master, reference))
        fallback = Row("f", "r", "src", "n/a", "n/a", [])
        self.assertEqual(row_presence(fallback), (False, False))


if __name__ == "__main__":
    unittest.main()


def test_engine_warning_finding_is_projected_as_warning_and_relevant():
    from types import SimpleNamespace

    from gipler.classification import classify_row
    from gipler.gui.engine_analysis import rows_from_analysis_result

    entry = SimpleNamespace(
        relative_path="warn.txt",
        comparison="IDENTICAL",
        findings=(),
        evidence=(),
        auxiliary=(),
        present_in_master=True,
        present_in_reference=True,
        left_kind="FILE",
        right_kind="FILE",
        availability="AVAILABLE",
        relevant=False,
    )
    finding = SimpleNamespace(
        kind="WARNING",
        target="warn.txt",
        evidence=("git_warning",),
        message="",
    )
    result = SimpleNamespace(entries=(entry,), findings=(finding,))
    row = rows_from_analysis_result(result, "ref")[0]
    assert row.warnings == ("git_warning",)
    assert classify_row(row).matches(HomeView.RELEVANT)
