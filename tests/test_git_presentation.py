"""Unit tests for the shared Git presentation layer (phase 2D.3.3.3C)."""

from __future__ import annotations

import csv
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitObservationResult,
    GitSeverity,
)
from gipler.git_integration import GitError, GitOperationResult
from gipler.git_presentation import (
    GitPresentation,
    present_git_error,
    present_git_failure,
    present_git_observation,
    present_git_operation,
)

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "docs/architecture/i18n/I18N_PHASE_2D3_3_3B_CODE_TABLE.csv"


def _table() -> dict[str, dict[str, str]]:
    with TABLE.open(encoding="utf-8", newline="") as handle:
        return {row["code"]: row for row in csv.DictReader(handle)}


def _diagnostic(**kwargs) -> GitDiagnostic:
    return GitDiagnostic(
        command=("git", "-C", "/tmp/repo", "status"),
        returncode=1,
        phase="status",
        **kwargs,
    )


class MessageTableTests(unittest.TestCase):
    def setUp(self):
        self.table = _table()

    def test_every_active_code_has_its_frozen_message(self):
        active = {
            code: row
            for code, row in self.table.items()
            if row["classification"] in {"active_dedicated", "active_generic"}
        }
        self.assertTrue(active)
        for code, row in active.items():
            parameters = {"timeout": 30} if code == "GIT_TIMEOUT" else {}
            failure = GitFailure(
                code=code,
                operation="operation",
                severity=GitSeverity.ERROR,
                diagnostic=_diagnostic(),
                parameters=parameters,
            )
            presentation = present_git_failure(
                failure,
                translator=lambda source, n: source,
            )
            expected = row["message_es"].replace("%1", "30")
            self.assertEqual(presentation.code, code, code)
            self.assertEqual(presentation.message, expected, code)
            self.assertIs(presentation.severity, GitSeverity.ERROR, code)

    def test_injected_translation_preserves_placeholders(self):
        failure = GitFailure(
            code="GIT_TIMEOUT",
            operation="fetch",
            severity=GitSeverity.ERROR,
            diagnostic=_diagnostic(),
            parameters={"timeout": 7, "n": 3},
        )
        calls: list[tuple[str, int]] = []

        def translator(source: str, n: int = -1) -> str:
            calls.append((source, n))
            return "T:" + source

        presentation = present_git_failure(failure, translator=translator)
        self.assertEqual(presentation.message, (
            "T:Git no respondió en 7 segundos. "
            "La operación se detuvo sin descartar cambios."
        ))
        self.assertTrue(any(n == 3 for _source, n in calls))
        self.assertNotIn("%1", presentation.message)

    def test_reserved_unknown_and_alias_codes_use_fallback_without_aliasing(self):
        cases = {
            "GIT_WARNING": GitSeverity.WARNING,
            "GIT_PERMISSION_DENIED": GitSeverity.ERROR,
            "GIT_DISCARD_FAILED": GitSeverity.ERROR,
            "GIT_UNKNOWN": GitSeverity.ERROR,
            "GIT_UNSTAGE_FAILED": GitSeverity.ERROR,
            "CUSTOM_UNKNOWN": GitSeverity.ERROR,
        }
        for code, severity in cases.items():
            failure = GitFailure(
                code=code,
                operation="operation",
                severity=severity,
                diagnostic=_diagnostic(),
            )
            presentation = present_git_failure(failure)
            self.assertEqual(presentation.code, code)
            self.assertEqual(
                presentation.message,
                "Git no pudo completar la operación.",
                code,
            )
            self.assertIn(code, presentation.detail)
            self.assertIs(presentation.severity, severity)

    def test_missing_code_uses_fallback_and_records_absence(self):
        presentation = present_git_failure(
            GitFailure(
                code="",
                operation="fetch",
                severity=GitSeverity.ERROR,
                diagnostic=_diagnostic(),
            )
        )
        self.assertEqual(presentation.code, "GIT_COMMAND_FAILED")
        self.assertIn("code_original=<empty>", presentation.detail)
        self.assertIn("code=GIT_COMMAND_FAILED", presentation.detail)

    def test_primary_and_secondary_warnings_remain_independent(self):
        primary = GitFailure(
            code="GIT_REMOTE_QUERY_FAILED",
            operation="remotes",
            severity=GitSeverity.ERROR,
            diagnostic=_diagnostic(),
        )
        secondary = GitFailure(
            code="GIT_COMMAND_FAILED",
            operation="files_ignored",
            severity=GitSeverity.ERROR,
            diagnostic=_diagnostic(),
        )
        presentation = present_git_failure(
            primary,
            warnings=(primary, secondary),
        )
        self.assertEqual(presentation.code, "GIT_REMOTE_QUERY_FAILED")
        self.assertEqual(len(presentation.warnings), 1)
        self.assertEqual(
            presentation.warnings[0].code,
            "GIT_COMMAND_FAILED",
        )
        self.assertFalse(presentation.partial)

    def test_missing_code_warning_is_kept_with_fallback(self):
        primary = GitFailure(
            code="GIT_REMOTE_QUERY_FAILED",
            operation="remotes",
            severity=GitSeverity.ERROR,
            diagnostic=_diagnostic(),
        )
        warning = GitFailure(
            code="GIT_UNSTAGE_FAILED",
            operation="unstage",
            severity=GitSeverity.WARNING,
            diagnostic=_diagnostic(),
        )
        presentation = present_git_failure(primary, warnings=(warning,))
        self.assertEqual(presentation.warnings[0].code, "GIT_UNSTAGE_FAILED")
        self.assertEqual(
            presentation.warnings[0].message,
            "Git no pudo completar la operación.",
        )


class OperationTests(unittest.TestCase):
    def test_success_keeps_empty_code_and_uses_operation_message(self):
        result = GitOperationResult(
            kind="fetch",
            repository="/tmp/repo",
            ok=True,
            message="legacy message",
            code="",
        )
        presentation = present_git_operation(result)
        self.assertIsInstance(presentation, GitPresentation)
        self.assertEqual(presentation.code, "")
        self.assertIs(presentation.severity, GitSeverity.INFO)
        self.assertEqual(presentation.message, "Fetch completado.")
        self.assertFalse(presentation.partial)
        self.assertEqual(presentation.warnings, ())

    def test_operation_failure_uses_failure_code_not_legacy_message(self):
        diagnostic = _diagnostic()
        failure = GitFailure(
            code="GIT_TIMEOUT",
            operation="fetch",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters={"timeout": 12},
        )
        result = GitOperationResult(
            kind="fetch",
            repository="/tmp/repo",
            ok=False,
            message="legacy text that must not identify the failure",
            diagnostic=diagnostic,
            failure=failure,
        )
        presentation = present_git_operation(result)
        self.assertEqual(presentation.code, "GIT_TIMEOUT")
        self.assertIn("12", presentation.message)
        self.assertNotIn("legacy text", presentation.message)
        self.assertIn("returncode=1", presentation.detail)

    def test_operation_failure_without_code_uses_fallback(self):
        result = GitOperationResult(
            kind="push",
            repository="/tmp/repo",
            ok=False,
            message="raw legacy failure",
            code="",
            stdout="out",
            stderr="err",
        )
        presentation = present_git_operation(result)
        self.assertEqual(presentation.code, "GIT_COMMAND_FAILED")
        self.assertEqual(
            presentation.message,
            "Git no pudo completar la operación.",
        )
        self.assertNotIn("raw legacy failure", presentation.message)
        self.assertIn("stdout_chars=3", presentation.detail)
        self.assertIn("stderr_chars=3", presentation.detail)


class ObservationTests(unittest.TestCase):
    def test_complete_observation_is_success(self):
        result = GitObservationResult(
            repository="/tmp/repo",
            status=object(),
            files=(),
            complete=True,
        )
        presentation = present_git_observation(result)
        self.assertEqual(presentation.code, "")
        self.assertIs(presentation.severity, GitSeverity.INFO)
        self.assertFalse(presentation.partial)
        self.assertEqual(presentation.warnings, ())
        self.assertEqual(presentation.message, "")

    def test_partial_observation_keeps_primary_failure_and_partial_flag(self):
        failure = GitFailure(
            code="GIT_REMOTE_QUERY_FAILED",
            operation="remotes",
            severity=GitSeverity.ERROR,
            diagnostic=_diagnostic(),
        )
        result = GitObservationResult(
            repository="/tmp/repo",
            status=object(),
            files=(),
            failure=failure,
            diagnostic=failure.diagnostic,
            severity=GitSeverity.ERROR,
            complete=False,
        )
        presentation = present_git_observation(result)
        self.assertTrue(presentation.partial)
        self.assertEqual(presentation.code, "GIT_REMOTE_QUERY_FAILED")
        self.assertEqual(
            presentation.message,
            "No se pudieron consultar los remotos Git.",
        )

    def test_observation_warnings_are_independent(self):
        warning = GitFailure(
            code="GIT_WARNING",
            operation="status",
            severity=GitSeverity.WARNING,
            diagnostic=_diagnostic(),
        )
        result = GitObservationResult(
            repository="/tmp/repo",
            status=object(),
            files=(),
            warnings=(warning,),
            complete=False,
            severity=GitSeverity.WARNING,
        )
        presentation = present_git_observation(result)
        self.assertEqual(presentation.code, "")
        self.assertIs(presentation.severity, GitSeverity.WARNING)
        self.assertTrue(presentation.partial)
        self.assertEqual(len(presentation.warnings), 1)
        self.assertEqual(presentation.warnings[0].code, "GIT_WARNING")
        self.assertFalse(presentation.warnings[0].partial)


class ErrorTests(unittest.TestCase):
    def test_git_error_uses_code_and_diagnostic(self):
        diagnostic = _diagnostic()
        exc = GitError(
            "exception text must not be the message",
            code="GIT_TIMEOUT",
            diagnostic=diagnostic,
        )
        presentation = present_git_error(exc)
        self.assertEqual(presentation.code, "GIT_TIMEOUT")
        self.assertEqual(
            presentation.message,
            "Git no respondió en %1 segundos. La operación se detuvo sin descartar cambios.",
        )
        self.assertNotIn("exception text", presentation.message)
        self.assertIn("returncode=1", presentation.detail)

    def test_git_error_without_code_uses_fallback_without_exception_text(self):
        exc = GitError(
            "password=super-secret",
            stderr="password=super-secret",
            returncode=1,
        )
        presentation = present_git_error(exc)
        self.assertEqual(presentation.code, "GIT_COMMAND_FAILED")
        self.assertEqual(
            presentation.message,
            "Git no pudo completar la operación.",
        )
        self.assertNotIn("super-secret", presentation.message)
        self.assertNotIn("super-secret", presentation.detail)
        self.assertIn("stderr_chars=21", presentation.detail)


class SecurityAndImportTests(unittest.TestCase):
    def test_secrets_and_raw_streams_are_not_in_presentation(self):
        diagnostic = GitDiagnostic(
            command=(
                "git",
                "clone",
                "https://user:super-secret@example.test/repo",
                "--token=abc123",
            ),
            returncode=1,
            stdout="stdout-secret",
            stderr="password=stderr-secret",
            phase="operation",
            parameters={"token": "abc123", "remote": "https://u:p@example.test/r"},
        )
        failure = GitFailure(
            code="GIT_COMMAND_FAILED",
            operation="fetch",
            severity=GitSeverity.ERROR,
            diagnostic=diagnostic,
        )
        presentation = present_git_failure(failure)
        combined = presentation.message + "\n" + presentation.detail
        self.assertNotIn("super-secret", combined)
        self.assertNotIn("abc123", combined)
        self.assertNotIn("stdout-secret", combined)
        self.assertNotIn("stderr-secret", combined)
        self.assertIn("<redacted>", presentation.detail)
        self.assertIn("stdout_chars=13", presentation.detail)
        self.assertIn("stderr_chars=22", presentation.detail)

    def test_failure_parameters_are_sanitized_in_detail(self):
        failure = GitFailure(
            code="GIT_COMMAND_FAILED",
            operation="fetch",
            severity=GitSeverity.ERROR,
            diagnostic=_diagnostic(),
            parameters={
                "token": "abc123",
                "remote": "https://u:p@example.test/repo",
            },
        )
        presentation = present_git_failure(failure)
        self.assertNotIn("abc123", presentation.detail)
        self.assertNotIn("u:p@", presentation.detail)
        self.assertIn("<redacted>", presentation.detail)

    def test_import_does_not_load_qtwidgets(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; import gipler.git_presentation; "
                    "raise SystemExit(1 if 'PySide6.QtWidgets' in sys.modules else 0)"
                ),
            ],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_import_order_has_no_circular_import(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; import gipler.git_presentation; "
                    "raise SystemExit(1 if 'gipler.git_integration' in sys.modules else 0)"
                ),
            ],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
