"""Coherencia de exclusiones en SummaryPanel (AUD-001 etapa 1B.2.2)."""
from __future__ import annotations

import inspect
import unittest
from types import SimpleNamespace

from gipler.gui.summary_panel import SummaryPanel


def _row(path: str, *, axis_a="modified_in_dev", axis_b="tracked_modified", incidences=()):
    return SimpleNamespace(
        path=path,
        axis_a=axis_a,
        axis_b=axis_b,
        incidences=list(incidences),
        owner="Referencia",
        copy_blockers=(),
        selection_key=None,
    )


class SummaryPanelExclusionTests(unittest.TestCase):
    def test_summary_has_no_duplicate_exclusion_contract(self):
        parameters = inspect.signature(SummaryPanel._is_relevant).parameters
        self.assertNotIn("exclusion_patterns", parameters)
        parameters = inspect.signature(SummaryPanel._matches_view).parameters
        self.assertNotIn("exclusion_patterns", parameters)

    def test_analysis_authority_marks_excluded_rows_without_repatterning(self):
        row = _row("dir/file.txt")
        self.assertTrue(SummaryPanel._is_relevant(row))
        self.assertTrue(SummaryPanel._matches_view(row, "relevantes"))

    def test_excluded_incidence_is_not_relevant_but_ignored_is_master_relevant(self):
        self.assertFalse(
            SummaryPanel._is_relevant(_row("file.txt", incidences=("excluded",)))
        )
        self.assertTrue(
            SummaryPanel._is_relevant(_row("file.txt", axis_b="ignored"))
        )

    def test_visible_non_excluded_row_remains_relevant(self):
        self.assertTrue(SummaryPanel._is_relevant(_row("keep.txt")))
        self.assertTrue(
            SummaryPanel._matches_view(_row("keep.txt"), "relevantes")
        )


if __name__ == "__main__":
    unittest.main()
