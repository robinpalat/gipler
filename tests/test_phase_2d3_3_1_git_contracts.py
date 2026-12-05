"""Unit tests for the stable Git diagnostic, failure and observation contracts."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from pathlib import Path

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitObservationResult,
    GitSeverity,
)
from gipler.git_integration import GitOperationResult

ROOT = Path(__file__).resolve().parents[1]


class GitDiagnosticTests(unittest.TestCase):
    def test_success_diagnostic_preserves_output(self):
        diagnostic = GitDiagnostic(
            command=("git", "status", "--porcelain=v2"),
            returncode=0,
            stdout="out\n",
            stderr="warning\n",
            phase="status",
        )
        self.assertEqual(diagnostic.returncode, 0)
        self.assertEqual(diagnostic.stdout, "out\n")
        self.assertEqual(diagnostic.stderr, "warning\n")
        self.assertTrue(diagnostic.started)
        self.assertFalse(diagnostic.timed_out)

    def test_process_not_started_has_no_invented_exit_code(self):
        diagnostic = GitDiagnostic(
            command=("git", "status"),
            returncode=None,
            phase="status",
            started=False,
        )
        self.assertIsNone(diagnostic.returncode)
        self.assertFalse(diagnostic.started)
        self.assertFalse(diagnostic.timed_out)

    def test_timeout_is_distinct_from_not_started(self):
        diagnostic = GitDiagnostic(
            command=("git", "status"),
            returncode=None,
            stdout="",
            stderr="",
            phase="status",
            started=True,
            timed_out=True,
        )
        self.assertTrue(diagnostic.started)
        self.assertTrue(diagnostic.timed_out)
        self.assertIsNone(diagnostic.returncode)

    def test_command_and_parameters_are_redacted(self):
        diagnostic = GitDiagnostic(
            command=(
                "git",
                "clone",
                "https://user:super-secret@example.test/repo",
                "--token=abc123",
            ),
            stdout="token=abc123",
            stderr="password=super-secret",
            parameters={"token": "abc123", "remote": "https://u:p@example.test/r"},
        )
        self.assertNotIn("super-secret", repr(diagnostic))
        self.assertNotIn("abc123", repr(diagnostic))
        self.assertIn("<redacted>", diagnostic.command[2])
        self.assertEqual(diagnostic.parameters["token"], "<redacted>")
        self.assertEqual(diagnostic.stdout, "token=abc123")
        self.assertEqual(diagnostic.stderr, "password=super-secret")


class GitFailureTests(unittest.TestCase):
    def test_semantic_fields_and_unknown_retryability(self):
        failure = GitFailure(
            code="GIT_TIMEOUT",
            operation="fetch",
            severity="error",
            retryable=None,
            parameters={"remote": "origin"},
        )
        self.assertIs(failure.severity, GitSeverity.ERROR)
        self.assertIsNone(failure.retryable)
        self.assertEqual(failure.parameters["remote"], "origin")

    def test_warning_and_known_retryable(self):
        failure = GitFailure(
            code="GIT_WARNING",
            operation="fetch",
            severity=GitSeverity.WARNING,
            retryable=True,
        )
        self.assertIs(failure.severity, GitSeverity.WARNING)
        self.assertTrue(failure.retryable)

    def test_failure_repr_does_not_expose_diagnostic(self):
        diagnostic = GitDiagnostic(
            command=("git", "fetch"),
            stdout="secret-token",
            stderr="private-token",
            phase="operation",
        )
        failure = GitFailure(
            code="AUTHENTICATION_FAILED",
            operation="fetch",
            diagnostic=diagnostic,
        )
        rendered = repr(failure)
        self.assertNotIn("secret-token", rendered)
        self.assertNotIn("private-token", rendered)
        self.assertNotIn("git", rendered)


class GitOperationResultCompatibilityTests(unittest.TestCase):
    def test_legacy_positional_constructor_is_unchanged(self):
        result = GitOperationResult(
            "push",
            "/repo",
            False,
            "message",
            "out",
            "err",
            128,
            False,
            "PUSH_REJECTED",
        )
        self.assertEqual(result.kind, "push")
        self.assertEqual(result.repository, "/repo")
        self.assertFalse(result.ok)
        self.assertEqual(result.message, "message")
        self.assertEqual(result.stdout, "out")
        self.assertEqual(result.stderr, "err")
        self.assertEqual(result.returncode, 128)
        self.assertFalse(result.refresh_comparison)
        self.assertEqual(result.code, "PUSH_REJECTED")
        self.assertIsNone(result.diagnostic)
        self.assertIsNone(result.severity)
        self.assertEqual(result.parameters, {})
        self.assertIsNone(result.failure)

    def test_new_fields_are_optional_and_named(self):
        diagnostic = GitDiagnostic(command=("git", "fetch"), returncode=1)
        failure = GitFailure(
            code="GIT_COMMAND_FAILED",
            operation="fetch",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"phase": "operation"},
        )
        result = GitOperationResult(
            kind="fetch",
            repository="/repo",
            ok=False,
            message="fallback",
            failure=failure,
        )
        self.assertEqual(result.code, "GIT_COMMAND_FAILED")
        self.assertIs(result.severity, GitSeverity.ERROR)
        self.assertIs(result.diagnostic, diagnostic)
        self.assertEqual(result.parameters, {"phase": "operation"})
        self.assertIs(result.failure, failure)

    def test_contradictory_legacy_and_semantic_fields_are_rejected(self):
        failure = GitFailure(code="GIT_TIMEOUT", severity=GitSeverity.ERROR)
        with self.assertRaises(ValueError):
            GitOperationResult(
                "fetch", "/repo", False, "m", code="OTHER", failure=failure
            )
        with self.assertRaises(ValueError):
            GitOperationResult(
                "fetch", "/repo", False, "m",
                severity=GitSeverity.WARNING, failure=failure,
            )


class GitObservationResultTests(unittest.TestCase):
    def test_success_without_remote_is_not_a_remote_failure(self):
        status = SimpleNamespace(remotes=(), remote_urls=())
        result = GitObservationResult(repository="/repo", status=status, files=())
        self.assertTrue(result.ok)
        self.assertIsNone(result.failure)
        self.assertEqual(status.remotes, ())

    def test_remote_query_failure_is_not_an_empty_success(self):
        failure = GitFailure(
            code="REMOTE_QUERY_FAILED",
            operation="status",
            severity=GitSeverity.ERROR,
        )
        result = GitObservationResult(
            repository="/repo",
            status=None,
            failure=failure,
            diagnostic=GitDiagnostic(command=("git", "remote", "-v"), returncode=1),
            complete=False,
        )
        self.assertFalse(result.ok)
        self.assertIs(result.failure, failure)
        self.assertIsNotNone(result.diagnostic)
        self.assertFalse(result.complete)

    def test_partial_observation_is_explicit(self):
        status = SimpleNamespace(remotes=(), remote_urls=())
        result = GitObservationResult(
            repository="/repo", status=status, files=(), complete=False
        )
        self.assertFalse(result.ok)
        self.assertTrue(result.has_data)
        self.assertTrue(result.partial)

    def test_warning_is_not_error(self):
        warning = GitFailure(
            code="GIT_WARNING",
            severity=GitSeverity.WARNING,
        )
        result = GitObservationResult(
            repository="/repo",
            status=SimpleNamespace(),
            warnings=(warning,),
            severity=GitSeverity.WARNING,
        )
        self.assertTrue(result.ok)
        self.assertIsNone(result.failure)
        self.assertEqual(result.warnings, (warning,))


class ContractIsolationTests(unittest.TestCase):
    def test_contracts_module_does_not_import_qt(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (str(ROOT), env.get("PYTHONPATH")) if part
        )
        script = (
            "import sys\n"
            "from gipler.git_contracts import GitDiagnostic, GitFailure, GitObservationResult, GitSeverity\n"
            "assert 'PySide6' not in sys.modules\n"
            "assert 'PySide6.QtWidgets' not in sys.modules\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
