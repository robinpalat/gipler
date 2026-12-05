"""Isolated tests for the migrated conventional Git operation paths."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from gipler.git_contracts import GitDiagnostic, GitFailure, GitSeverity
from gipler.git_integration import (
    GitError,
    GitOperationResult,
    GitRepository,
    classify_git_failure,
    run_operation,
)

REPO = "/tmp/repo"


def _completed(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class RunOperationTests(unittest.TestCase):
    def _run(self, kind="fetch", *, result=None, error=None, staged=True):
        with (
            patch("gipler.git_integration.detect_repository", return_value=GitRepository(REPO, REPO)),
            patch("gipler.git_integration._git_executable", return_value="/usr/bin/git"),
            patch("gipler.git_integration.has_staged_changes", return_value=staged),
            patch("gipler.git_integration._run_sync", side_effect=error or (lambda *a, **k: result)),
        ):
            return run_operation(REPO, kind, message="message")

    def test_success_without_stderr(self):
        result = self._run(result=_completed(0))
        self.assertTrue(result.ok)
        self.assertEqual(result.code, "")
        self.assertIsNone(result.failure)
        self.assertIs(result.severity, GitSeverity.INFO)
        self.assertEqual(result.diagnostic.returncode, 0)
        self.assertEqual(result.diagnostic.stdout, "")
        self.assertEqual(result.diagnostic.stderr, "")
        self.assertEqual(result.diagnostic.phase, "operation")
        self.assertTrue(result.diagnostic.command)

    def test_success_with_stderr_preserves_diagnostic_without_failure(self):
        result = self._run(result=_completed(0, stderr="warning: advisory\n"))
        self.assertTrue(result.ok)
        self.assertIsNone(result.failure)
        self.assertIs(result.severity, GitSeverity.INFO)
        self.assertEqual(result.stderr, "warning: advisory\n")
        self.assertEqual(result.diagnostic.stderr, "warning: advisory\n")

    def test_unknown_failure_empty_stderr_uses_generic_code(self):
        result = self._run(result=_completed(128))
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "GIT_COMMAND_FAILED")
        self.assertIsNotNone(result.failure)
        self.assertEqual(result.failure.code, "GIT_COMMAND_FAILED")
        self.assertIs(result.severity, GitSeverity.ERROR)
        self.assertEqual(result.returncode, 128)
        self.assertIn("Git terminó", result.message)

    def test_localized_or_unexpected_stderr_does_not_change_code(self):
        english = self._run(result=_completed(128, stderr="fatal: unexpected failure"))
        localized = self._run(result=_completed(128, stderr="fatal: error inesperado"))
        self.assertEqual(english.code, "GIT_COMMAND_FAILED")
        self.assertEqual(localized.code, "GIT_COMMAND_FAILED")
        self.assertEqual(english.failure.code, localized.failure.code)
        self.assertEqual(localized.stderr, "fatal: error inesperado")

    def test_auth_and_push_rejection_codes_are_preserved(self):
        auth = self._run(
            "push", result=_completed(128, stderr="fatal: Authentication failed")
        )
        self.assertEqual(auth.code, "AUTHENTICATION_FAILED")
        self.assertEqual(auth.failure.code, "AUTHENTICATION_FAILED")
        rejected = self._run(
            "push",
            result=_completed(1, stderr="! [rejected] main -> main (non-fast-forward)"),
        )
        self.assertEqual(rejected.code, "PUSH_REJECTED")
        self.assertEqual(rejected.failure.code, "PUSH_REJECTED")

    def test_timeout_diagnostic_is_structured(self):
        diagnostic = GitDiagnostic(
            command=("git", "-C", REPO, "fetch"),
            phase="execute",
            started=True,
            timed_out=True,
        )
        error = GitError(
            "Git no respondió",
            diagnostic=diagnostic,
        )
        result = self._run(error=error)
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "GIT_TIMEOUT")
        self.assertEqual(result.failure.code, "GIT_TIMEOUT")
        self.assertTrue(result.diagnostic.timed_out)
        self.assertIsNone(result.diagnostic.returncode)

    def test_missing_executable_does_not_invent_returncode(self):
        with (
            patch("gipler.git_integration.detect_repository", return_value=GitRepository(REPO, REPO)),
            patch("gipler.git_integration._git_executable", return_value=None),
        ):
            result = run_operation(REPO, "fetch")
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "GIT_EXECUTABLE_MISSING")
        self.assertFalse(result.diagnostic.started)
        self.assertIsNone(result.diagnostic.returncode)

    def test_repository_missing_has_structured_failure(self):
        with patch("gipler.git_integration.detect_repository", return_value=None):
            result = run_operation(REPO, "fetch")
        self.assertEqual(result.code, "NOT_A_GIT_REPOSITORY")
        self.assertEqual(result.failure.code, "NOT_A_GIT_REPOSITORY")
        self.assertEqual(result.diagnostic.phase, "detect")

    def test_commit_without_staged_changes_has_code(self):
        result = self._run("commit", result=_completed(0), staged=False)
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "COMMIT_NOTHING_STAGED")
        self.assertEqual(result.failure.code, "COMMIT_NOTHING_STAGED")

    def test_commit_message_is_redacted_in_command(self):
        result = self._run(
            "commit",
            result=_completed(0),
            staged=True,
        )
        self.assertNotIn("message", result.diagnostic.command)
        self.assertIn("<redacted>", result.diagnostic.command)


class ClassifierTests(unittest.TestCase):
    def test_structured_conflict_beats_text(self):
        diagnostic = GitDiagnostic(
            command=("git", "add", "--", "x"),
            returncode=1,
            stderr="localized text",
            phase="stage",
        )
        failure = classify_git_failure(
            "stage", diagnostic, unmerged=1, repository=REPO
        )
        self.assertEqual(failure.code, "GIT_CONFLICT")
        self.assertEqual(failure.operation, "stage")

    def test_stage_without_conflict_is_stage_failed(self):
        diagnostic = GitDiagnostic(command=("git", "add"), returncode=1)
        failure = classify_git_failure("stage", diagnostic, unmerged=0)
        self.assertEqual(failure.code, "STAGE_FAILED")

    def test_unstage_failure_has_its_own_code(self):
        diagnostic = GitDiagnostic(command=("git", "restore", "--staged"), returncode=1)
        failure = classify_git_failure("unstage", diagnostic)
        self.assertEqual(failure.code, "UNSTAGE_FAILED")

    def test_unknown_returns_no_retryability(self):
        diagnostic = GitDiagnostic(
            command=("git", "fetch"),
            returncode=1,
            stderr="fatal: unrecognized condition",
        )
        failure = classify_git_failure("fetch", diagnostic)
        self.assertEqual(failure.code, "GIT_COMMAND_FAILED")
        self.assertIsNone(failure.retryable)

    def test_classifier_does_not_require_ui(self):
        failure = GitFailure(code="GIT_TIMEOUT", operation="fetch")
        self.assertEqual(failure.code, "GIT_TIMEOUT")
        self.assertIsNone(failure.retryable)


class CompatibilityTests(unittest.TestCase):
    def test_legacy_result_constructor_still_works(self):
        result = GitOperationResult(
            "fetch", REPO, True, "ok", "", "", 0, False, ""
        )
        self.assertTrue(result.ok)
        self.assertEqual(result.message, "ok")
        self.assertIsNone(result.failure)

    def test_new_result_fields_can_be_combined(self):
        diagnostic = GitDiagnostic(command=("git", "fetch"), returncode=1)
        failure = GitFailure(
            "GIT_TIMEOUT", operation="fetch", diagnostic=diagnostic
        )
        result = GitOperationResult(
            "fetch", REPO, False, "timeout", failure=failure
        )
        self.assertEqual(result.code, "GIT_TIMEOUT")
        self.assertIs(result.failure, failure)
        self.assertIs(result.diagnostic, diagnostic)


if __name__ == "__main__":
    unittest.main()
