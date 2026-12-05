"""Contract and migration tests for internal Git scanner diagnostics."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from .helpers import commit_all, make_repo, write

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitQueryResult,
    GitSeverity,
)
from gipler.git_integration import GitError
from gipler import scanner


def _diag(**kwargs) -> GitDiagnostic:
    values = {
        "command": ("git", "-C", "/tmp/repo", "ls-files"),
        "returncode": 0,
        "phase": "test",
    }
    values.update(kwargs)
    return GitDiagnostic(**values)


def _failure(code: str = "GIT_COMMAND_FAILED") -> GitFailure:
    diag = _diag(returncode=1)
    return GitFailure(
        code=code,
        operation="scanner",
        severity=GitSeverity.ERROR,
        diagnostic=diag,
    )


def _result(value, *, complete=True, failure=None) -> GitQueryResult:
    return GitQueryResult(
        value=value,
        diagnostic=(failure.diagnostic if failure else _diag()),
        complete=complete,
        failure=failure,
    )


class GitQueryResultTests(unittest.TestCase):
    def test_result_properties_distinguish_empty_and_partial(self):
        empty = _result(frozenset())
        self.assertTrue(empty.ok)
        self.assertTrue(empty.empty)
        self.assertFalse(empty.partial)

        partial = _result(frozenset({"a"}), complete=False, failure=_failure())
        self.assertFalse(partial.ok)
        self.assertTrue(partial.partial)
        self.assertFalse(partial.empty)


class QueryTests(unittest.TestCase):
    def test_success_with_output(self):
        completed = SimpleNamespace(returncode=0, stdout="a\0b\0", stderr="")
        with patch("gipler.scanner.subprocess.run", return_value=completed):
            result = scanner._git_query("/tmp/repo", ["ls-files", "-z"])
        self.assertTrue(result.ok)
        self.assertFalse(result.empty)
        self.assertEqual(result.value, "a\0b\0")
        self.assertEqual(result.diagnostic.returncode, 0)

    def test_success_with_empty_output(self):
        completed = SimpleNamespace(returncode=0, stdout="", stderr="")
        with patch("gipler.scanner.subprocess.run", return_value=completed):
            result = scanner._git_query("/tmp/repo", ["ls-files", "-z"])
        self.assertTrue(result.ok)
        self.assertTrue(result.empty)
        self.assertIsNone(result.failure)

    def test_timeout_keeps_diagnostic(self):
        with patch(
            "gipler.scanner.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["git"], 120),
        ):
            result = scanner._git_query("/tmp/repo", ["ls-files"])
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "GIT_TIMEOUT")
        self.assertTrue(result.diagnostic.timed_out)
        self.assertTrue(result.diagnostic.started)

    def test_missing_executable_is_not_an_empty_result(self):
        with patch(
            "gipler.scanner.subprocess.run",
            side_effect=FileNotFoundError("git"),
        ):
            result = scanner._git_query("/tmp/repo", ["ls-files"])
        self.assertFalse(result.ok)
        self.assertIsNone(result.value)
        self.assertEqual(result.failure.code, "GIT_EXECUTABLE_MISSING")
        self.assertFalse(result.diagnostic.started)
        self.assertIsNone(result.diagnostic.returncode)

    def test_check_ignore_no_match_is_valid_empty(self):
        completed = SimpleNamespace(returncode=1, stdout="", stderr="")
        with patch("gipler.scanner.subprocess.run", return_value=completed):
            result = scanner.git_ignored_paths_observed(
                "/tmp/repo", ["not-ignored.txt"]
            )
        self.assertTrue(result.ok)
        self.assertTrue(result.empty)
        self.assertEqual(result.diagnostic.returncode, 1)

    def test_nonzero_return_is_structured(self):
        completed = SimpleNamespace(returncode=1, stdout="", stderr="fatal")
        with patch("gipler.scanner.subprocess.run", return_value=completed):
            result = scanner._git_query("/tmp/repo", ["ls-files"])
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "GIT_COMMAND_FAILED")
        self.assertEqual(result.diagnostic.returncode, 1)
        self.assertEqual(result.diagnostic.stderr, "fatal")

    def test_malformed_raw_output(self):
        completed = SimpleNamespace(returncode=0, stdout="not a raw line\n", stderr="")
        with patch("gipler.scanner.subprocess.run", return_value=completed):
            result = scanner._git_raw_observed(
                "/tmp/repo", ["diff", "--raw"], phase="diff_raw"
            )
        self.assertFalse(result.ok)
        self.assertEqual(result.failure.code, "GIT_OUTPUT_MALFORMED")
        self.assertFalse(result.complete)
        self.assertEqual(result.diagnostic.phase, "parse")
        self.assertIsNotNone(result.value)

    def test_change_details_total_failure_has_no_value(self):
        with patch(
            "gipler.scanner.subprocess.run",
            side_effect=FileNotFoundError("git"),
        ):
            result = scanner.git_change_details_observed("/tmp/repo")
        self.assertFalse(result.ok)
        self.assertIsNone(result.value)
        self.assertFalse(result.partial)
        self.assertEqual(result.failure.code, "GIT_EXECUTABLE_MISSING")

    def test_legacy_git_sets_raises_on_query_failure(self):
        with patch(
            "gipler.scanner.git_sets_observed",
            return_value={
                "tracked": _result(None, complete=False, failure=_failure()),
                "modified": _result(frozenset()),
                "untracked": _result(frozenset()),
                "ignored": _result(frozenset()),
            },
        ):
            with self.assertRaises(GitError) as caught:
                scanner.git_sets("/tmp/repo")
        self.assertEqual(caught.exception.code, "GIT_COMMAND_FAILED")


class ScanTreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(self.repo, "tracked.txt"), "v1\n")
        commit_all(self.repo)

    def test_complete_observed_scan(self):
        result = scanner.scan_tree_observed(self.repo, git=True)
        self.assertTrue(result.complete)
        self.assertFalse(result.partial)
        self.assertIsNotNone(result.git)
        self.assertEqual(
            result.entries["tracked.txt"].git_state,
            "tracked_clean",
        )

    def test_valid_empty_git_result_is_complete(self):
        empty = make_repo(self.tmp.name, "empty")
        result = scanner.scan_tree_observed(empty, git=True)
        self.assertTrue(result.complete)
        self.assertIsNone(result.failure)
        self.assertEqual(result.entries, {})

    def test_indispensable_query_failure_does_not_mark_untracked(self):
        failure = _failure()
        failed = _result(None, complete=False, failure=failure)
        with (
            patch(
                "gipler.scanner.git_sets_observed",
                return_value={
                    "tracked": failed,
                    "modified": failed,
                    "untracked": failed,
                    "ignored": failed,
                },
            ),
            patch(
                "gipler.scanner.git_change_details_observed",
                return_value=_result({}),
            ),
        ):
            result = scanner.scan_tree_observed(self.repo, git=True)
        self.assertFalse(result.complete)
        self.assertTrue(result.partial)
        self.assertIs(result.failure, failure)
        entry = result.entries["tracked.txt"]
        self.assertEqual(entry.git_state, "")
        self.assertNotEqual(entry.git_state, "untracked")
        self.assertNotEqual(entry.git_state, "tracked_clean")

    def test_secondary_change_failure_keeps_sets_and_marks_partial(self):
        failure = _failure(code="GIT_OUTPUT_MALFORMED")
        with (
            patch(
                "gipler.scanner.git_sets_observed",
                return_value={
                    "tracked": _result(frozenset({"tracked.txt"})),
                    "modified": _result(frozenset()),
                    "untracked": _result(frozenset()),
                    "ignored": _result(frozenset()),
                },
            ),
            patch(
                "gipler.scanner.git_change_details_observed",
                return_value=_result(None, complete=False, failure=failure),
            ),
        ):
            result = scanner.scan_tree_observed(self.repo, git=True)
        self.assertFalse(result.complete)
        self.assertTrue(result.partial)
        self.assertEqual(result.entries["tracked.txt"].git_state, "tracked_clean")
        self.assertEqual(result.entries["tracked.txt"].git_change, "")
        self.assertIs(result.failure, failure)

    def test_legacy_scan_tree_raises_on_incomplete_observation(self):
        failure = _failure()
        failed_scan = scanner.GitScanResult(
            entries={},
            git=None,
            complete=False,
            failure=failure,
        )
        with patch("gipler.scanner.scan_tree_observed", return_value=failed_scan):
            with self.assertRaises(GitError) as caught:
                scanner.scan_tree(self.repo, git=True)
        self.assertEqual(caught.exception.code, "GIT_COMMAND_FAILED")

    def test_legacy_success_returns_dict(self):
        result = scanner.scan_tree(self.repo, git=True)
        self.assertIsInstance(result, dict)
        self.assertEqual(result["tracked.txt"].git_state, "tracked_clean")

    def test_ignored_query_failure_is_not_untracked(self):
        failure = _failure()
        failed = _result(None, complete=False, failure=failure)
        with patch(
            "gipler.scanner.git_ignored_paths_observed", return_value=failed
        ):
            with self.assertRaises(GitError):
                scanner.git_state_for_absent(self.repo, "absent.txt")
            with self.assertRaises(GitError):
                scanner.git_states_for_absent(self.repo, ["absent.txt"])


class ProfileAnalysisMigrationTests(unittest.TestCase):
    def test_profile_analysis_propagates_git_failure_without_untracked(self):
        from .helpers import make_profile
        from gipler.profile_analysis import analyze_profile

        with tempfile.TemporaryDirectory() as tmp:
            profile, _work, _roots = make_profile(
                tmp,
                sources=[{"id": "src", "name": "ref", "files": {}}],
            )
            failure = _failure()
            failed = _result(None, complete=False, failure=failure)
            with (
                patch(
                    "gipler.scanner.git_sets_observed",
                    return_value={
                        "tracked": failed,
                        "modified": failed,
                        "untracked": failed,
                        "ignored": failed,
                    },
                ),
                patch(
                    "gipler.scanner.git_change_details_observed",
                    return_value=_result(None, complete=False, failure=failure),
                ),
            ):
                analysis = analyze_profile(profile)
        self.assertFalse(analysis.git_complete)
        self.assertIs(analysis.git_failure, failure)
        self.assertTrue(analysis.git_observations)


if __name__ == "__main__":
    unittest.main()
