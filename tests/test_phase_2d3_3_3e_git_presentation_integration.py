"""GUI integration tests for localized Git presentation (2D.3.3.3E)."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from .helpers import commit_all, make_repo, write

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitObservationResult,
    GitSeverity,
)
from gipler.git_integration import (
    GitError,
    GitOperationResult,
    GitStatus,
    git_discard_file,
)
from gipler.git_presentation import present_git_error, present_git_operation
from gipler.gui.error_presentation import show_git_presentation
from gipler.gui.git_bar import GitBar
from gipler.gui.main_window import GiplerWindow
from gipler.i18n import install_i18n, remove_i18n

APP = QApplication.instance() or QApplication([])


def _repo(tmp: str) -> str:
    repo = make_repo(tmp, "repo")
    write(os.path.join(repo, "tracked.txt"), "v1\n")
    commit_all(repo)
    return repo


def _diag(**kwargs) -> GitDiagnostic:
    values = {
        "command": ("git", "-C", "/tmp/repo", "push"),
        "returncode": 1,
        "stderr": "raw failure text",
        "phase": "operation",
    }
    values.update(kwargs)
    return GitDiagnostic(**values)


def _failure(code: str, *, severity=GitSeverity.ERROR) -> GitFailure:
    return GitFailure(
        code=code,
        operation="push",
        severity=severity,
        diagnostic=_diag(),
    )


class GitBarIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = _repo(self.tmp.name)
        self.bar = GitBar(self.repo)
        self.addCleanup(self.bar.close)
        install_i18n(APP, preference="es", environ={})
        self.addCleanup(lambda: remove_i18n(APP))

    def _run(self, result, *, warning_patch=True):
        messages = []
        self.bar.message.connect(messages.append)
        context = patch("gipler.gui.git_bar.QMessageBox.warning") if warning_patch else None
        if context is None:
            self.bar._on_operation_finished(result)
        else:
            with context:
                self.bar._on_operation_finished(result)
        self.bar.message.disconnect(messages.append)
        return messages

    def test_success_is_localized_and_does_not_use_legacy_message(self):
        messages = self._run(
            GitOperationResult(
                kind="fetch",
                repository=self.repo,
                ok=True,
                message="legacy success text",
                code="",
            )
        )
        self.assertEqual(messages, ["Fetch completado."])
        self.assertEqual(self.bar.last_presentation.code, "")
        self.assertIs(self.bar.last_presentation.severity, GitSeverity.INFO)

    def test_failure_uses_semantic_message_without_raw_stderr(self):
        failure = _failure("GIT_TIMEOUT")
        failure = GitFailure(
            code="GIT_TIMEOUT",
            operation="push",
            severity=GitSeverity.ERROR,
            diagnostic=failure.diagnostic,
            parameters={"timeout": 4},
        )
        with patch("gipler.gui.git_bar.QMessageBox.warning") as warning:
            messages = self._run(
                GitOperationResult(
                    kind="push",
                    repository=self.repo,
                    ok=False,
                    message="raw failure text",
                    failure=failure,
                    diagnostic=failure.diagnostic,
                    severity=GitSeverity.ERROR,
                ),
                warning_patch=False,
            )
        self.assertEqual(len(messages), 1)
        self.assertIn("4", messages[0])
        self.assertNotIn("raw failure text", messages[0])
        warning.assert_called_once()
        self.assertNotIn("raw failure text", warning.call_args.args[2])
        self.assertEqual(self.bar.last_presentation.code, "GIT_TIMEOUT")

    def test_executable_conflict_precondition_and_auth_are_localized(self):
        cases = {
            "GIT_EXECUTABLE_MISSING": "No se encontró el ejecutable Git",
            "GIT_CONFLICT": "conflictos sin resolver",
            "GIT_PRECONDITION_FAILED": "no se puede completar",
            "AUTHENTICATION_FAILED": "No se pudo autenticar",
        }
        for code, expected in cases.items():
            failure = _failure(code)
            with patch("gipler.gui.git_bar.QMessageBox.warning"):
                messages = self._run(
                    GitOperationResult(
                        kind="push",
                        repository=self.repo,
                        ok=False,
                        message="legacy raw text",
                        failure=failure,
                        diagnostic=failure.diagnostic,
                        severity=GitSeverity.ERROR,
                    ),
                    warning_patch=False,
                )
            self.assertEqual(len(messages), 1, code)
            self.assertIn(expected, messages[0], code)
            self.assertNotIn("legacy raw text", messages[0], code)

    def test_unknown_code_uses_localized_fallback(self):
        failure = _failure("CUSTOM_UNKNOWN")
        with patch("gipler.gui.git_bar.QMessageBox.warning"):
            messages = self._run(
                GitOperationResult(
                    kind="push",
                    repository=self.repo,
                    ok=False,
                    message="legacy",
                    failure=failure,
                    diagnostic=failure.diagnostic,
                    severity=GitSeverity.ERROR,
                )
            )
        self.assertEqual(messages, ["Git no pudo completar la operación."])
        self.assertEqual(self.bar.last_presentation.code, "CUSTOM_UNKNOWN")

    def test_stage_and_unstage_failures_are_single_localized_notification(self):
        for kind, code in (("stage", "STAGE_FAILED"), ("unstage", "UNSTAGE_FAILED")):
            failure = GitFailure(
                code=code,
                operation=kind,
                severity=GitSeverity.ERROR,
                diagnostic=_diag(),
            )
            messages = self._run(
                GitOperationResult(
                    kind=kind,
                    repository=self.repo,
                    ok=False,
                    message="legacy raw",
                    failure=failure,
                    diagnostic=failure.diagnostic,
                    severity=GitSeverity.ERROR,
                )
            )
            self.assertEqual(len(messages), 1, kind)
            self.assertNotIn("legacy raw", messages[0], kind)

    def test_observation_partial_is_localized_and_not_complete(self):
        status = GitStatus(repository=self.repo, branch="master")
        self.bar._status = status
        failure = _failure("GIT_REMOTE_QUERY_FAILED")
        observation = GitObservationResult(
            repository=self.repo,
            status=status,
            files=(),
            failure=failure,
            diagnostic=failure.diagnostic,
            severity=GitSeverity.ERROR,
            complete=False,
        )
        messages = []
        self.bar.message.connect(messages.append)
        self.bar._on_observation(observation)
        self.bar.message.disconnect(messages.append)
        self.assertEqual(
            messages,
            ["No se pudieron consultar los remotos Git."],
        )
        self.assertTrue(self.bar.observation_presentation.partial)
        self.assertNotIn("raw failure text", self.bar.context_label.text())

    def test_observation_warnings_are_not_presented_as_primary_failure(self):
        status = GitStatus(repository=self.repo, branch="master")
        self.bar._status = status
        warning = _failure("GIT_WARNING", severity=GitSeverity.WARNING)
        observation = GitObservationResult(
            repository=self.repo,
            status=status,
            files=(),
            warnings=(warning,),
            complete=True,
            severity=GitSeverity.WARNING,
        )
        messages = []
        self.bar.message.connect(messages.append)
        self.bar._on_observation(observation)
        self.bar.message.disconnect(messages.append)
        self.assertEqual(self.bar.observation_presentation.code, "")
        self.assertEqual(len(self.bar.observation_presentation.warnings), 1)
        self.assertEqual(messages, ["Git no pudo completar la operación."])

    def test_observation_primary_and_warnings_are_separate(self):
        status = GitStatus(repository=self.repo, branch="master")
        self.bar._status = status
        primary = _failure("GIT_REMOTE_QUERY_FAILED")
        warning = _failure("GIT_COMMAND_FAILED")
        observation = GitObservationResult(
            repository=self.repo,
            status=status,
            files=(),
            failure=primary,
            diagnostic=primary.diagnostic,
            warnings=(warning,),
            severity=GitSeverity.ERROR,
            complete=False,
        )
        messages = []
        self.bar.message.connect(messages.append)
        self.bar._on_observation(observation)
        self.bar.message.disconnect(messages.append)
        self.assertEqual(messages, ["No se pudieron consultar los remotos Git."])
        self.assertEqual(
            [item.code for item in self.bar.observation_presentation.warnings],
            ["GIT_COMMAND_FAILED"],
        )
        self.assertTrue(self.bar.observation_presentation.partial)

    def test_observer_success_has_no_notification(self):
        status = GitStatus(repository=self.repo, branch="master")
        self.bar._status = status
        observation = GitObservationResult(
            repository=self.repo, status=status, files=(), complete=True
        )
        messages = []
        self.bar.message.connect(messages.append)
        self.bar._on_observation(observation)
        self.bar.message.disconnect(messages.append)
        self.assertEqual(messages, [])
        self.assertEqual(self.bar.observation_presentation.code, "")


class LanguageIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = _repo(self.tmp.name)
        install_i18n(APP, preference="en", environ={})
        self.addCleanup(lambda: remove_i18n(APP))

    def test_gitbar_success_and_failure_are_english(self):
        bar = GitBar(self.repo)
        self.addCleanup(bar.close)
        messages = []
        bar.message.connect(messages.append)
        with patch("gipler.gui.git_bar.QMessageBox.warning"):
            bar._on_operation_finished(
                GitOperationResult(
                    kind="fetch",
                    repository=self.repo,
                    ok=True,
                    message="legacy",
                    code="",
                )
            )
            bar._on_operation_finished(
                GitOperationResult(
                    kind="push",
                    repository=self.repo,
                    ok=False,
                    message="legacy",
                    failure=_failure("AUTHENTICATION_FAILED"),
                    diagnostic=_diag(),
                    severity=GitSeverity.ERROR,
                )
            )
        bar.message.disconnect(messages.append)
        self.assertIn("Fetch completed.", messages)
        self.assertTrue(any("Could not authenticate" in text for text in messages))


class NotificationTests(unittest.TestCase):
    def test_main_window_does_not_repeat_operation_message(self):
        window = SimpleNamespace(
            status=SimpleNamespace(showMessage=Mock()),
            _view_mode="git",
            git_tree_model=SimpleNamespace(commit_selected=set()),
            _git_commit_selection=set(),
        )
        result = GitOperationResult(
            kind="stage",
            repository="/tmp/repo",
            ok=True,
            message="Archivos preparados.",
        )
        GiplerWindow._on_git_commit_finished(window, result)
        window.status.showMessage.assert_not_called()


class GitErrorAndDiscardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = _repo(self.tmp.name)

    def test_git_error_uses_localized_presentation_and_separate_detail(self):
        exc = GitError(
            "raw secret text",
            code="GIT_TIMEOUT",
            diagnostic=_diag(stderr="password=secret"),
            stderr="password=secret",
            returncode=1,
        )
        presentation = present_git_error(exc)
        self.assertEqual(presentation.code, "GIT_TIMEOUT")
        self.assertNotIn("raw secret text", presentation.message)
        self.assertNotIn("password=secret", presentation.detail)
        self.assertEqual(
            sum(line.startswith("code=") for line in presentation.detail.splitlines()),
            1,
        )

    def test_discard_failure_uses_git_error_fallback(self):
        with self.assertRaises(GitError) as caught:
            git_discard_file(self.repo, "missing.txt")
        presentation = present_git_error(caught.exception)
        self.assertEqual(presentation.code, "GIT_COMMAND_FAILED")
        self.assertEqual(
            presentation.message,
            "Git no pudo completar la operación.",
        )
        self.assertEqual(presentation.warnings, ())

    def test_discard_success_is_presented_without_legacy_identity(self):
        write(os.path.join(self.repo, "tracked.txt"), "changed\n")
        result = git_discard_file(self.repo, "tracked.txt")
        presentation = present_git_operation(result)
        self.assertEqual(presentation.code, "")
        self.assertIs(presentation.severity, GitSeverity.INFO)
        self.assertNotEqual(presentation.message, result.message)

    def test_git_error_dialog_keeps_detail_separate(self):
        presentation = present_git_error(
            GitError(
                "raw secret text",
                stderr="raw failure text",
                returncode=1,
            )
        )

        class FakeMessageBox:
            Icon = SimpleNamespace(Critical=1, Warning=2)
            StandardButton = SimpleNamespace(Ok=3)
            last = None

            def __init__(self, parent=None):
                FakeMessageBox.last = self
                self.text = ""
                self.detail = ""
                self.executed = False

            def setIcon(self, icon):
                self.icon = icon

            def setWindowTitle(self, title):
                self.title = title

            def setText(self, text):
                self.text = text

            def setDetailedText(self, text):
                self.detail = text

            def setStandardButtons(self, buttons):
                self.buttons = buttons

            def exec(self):
                self.executed = True

        with patch("PySide6.QtWidgets.QMessageBox", FakeMessageBox):
            show_git_presentation(None, presentation)
        box = FakeMessageBox.last
        self.assertIn("Git no pudo completar la operación.", box.text)
        self.assertNotIn("raw failure text", box.text)
        self.assertIn("returncode=1", box.detail)
        self.assertTrue(box.executed)


if __name__ == "__main__":
    unittest.main()
