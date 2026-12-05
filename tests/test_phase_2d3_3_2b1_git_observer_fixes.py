"""Correcciones del observador Git: semántica, warnings y consumidor GUI."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from .helpers import commit_all, make_repo, write

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitObservationResult,
    GitSeverity,
)
from gipler.git_integration import observe_git_status_files
from gipler.gui.git_bar import GitBar

APP = QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _remote_failure() -> GitFailure:
    return GitFailure(
        code="GIT_REMOTE_QUERY_FAILED",
        operation="remotes",
        severity=GitSeverity.ERROR,
        diagnostic=GitDiagnostic(
            command=("git", "remote", "-v"),
            returncode=1,
            stderr="remote failed",
            phase="remotes",
        ),
    )


class ObservationSemanticsTests(unittest.TestCase):
    def test_complete_success_is_ok_and_not_partial(self):
        result = GitObservationResult(
            repository="/repo",
            status=object(),
            complete=True,
        )
        self.assertTrue(result.ok)
        self.assertTrue(result.complete)
        self.assertFalse(result.partial)
        self.assertTrue(result.has_data)
        self.assertIsNone(result.failure)

    def test_incomplete_with_usable_data_is_not_ok_but_partial(self):
        result = GitObservationResult(
            repository="/repo",
            status=object(),
            complete=False,
        )
        self.assertFalse(result.ok)
        self.assertTrue(result.partial)
        self.assertTrue(result.has_data)

    def test_incomplete_with_failure_and_data_is_partial(self):
        failure = _remote_failure()
        result = GitObservationResult(
            repository="/repo",
            status=object(),
            failure=failure,
            complete=False,
        )
        self.assertFalse(result.ok)
        self.assertTrue(result.partial)
        self.assertIs(result.failure, failure)

    def test_total_failure_is_not_partial(self):
        result = GitObservationResult(
            repository="/repo",
            status=None,
            files=(),
            failure=_remote_failure(),
            complete=False,
        )
        self.assertFalse(result.ok)
        self.assertFalse(result.partial)
        self.assertFalse(result.has_data)

    def test_complete_warning_does_not_break_success(self):
        warning = GitFailure(code="GIT_WARNING", severity=GitSeverity.WARNING)
        result = GitObservationResult(
            repository="/repo",
            status=object(),
            complete=True,
            warnings=(warning,),
            severity=GitSeverity.WARNING,
        )
        self.assertTrue(result.ok)
        self.assertFalse(result.partial)
        self.assertIsNone(result.failure)
        self.assertEqual(result.warnings, (warning,))


class WarningCompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_remote_failure_is_not_duplicated_in_warnings(self):
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)
        remote_failure = _remote_failure()
        with patch(
            "gipler.git_integration._read_remotes_observation",
            return_value=((), (), remote_failure),
        ):
            observed = observe_git_status_files(repo)

        self.assertIs(observed.failure, remote_failure)
        self.assertEqual(observed.warnings, ())
        self.assertTrue(observed.partial)

    def test_secondary_failure_preserves_remote_failure_only_once(self):
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)
        remote_failure = _remote_failure()
        file_failure = GitFailure(
            code="GIT_COMMAND_FAILED",
            operation="files_ignored",
            severity=GitSeverity.ERROR,
        )

        def fake_file_list(git, repository, args, *, phase, timeout=10):
            if phase == "files_ignored":
                return (), file_failure
            if phase == "files_tracked":
                return ("tracked.txt",), None
            return (), None

        with (
            patch(
                "gipler.git_integration._read_remotes_observation",
                return_value=((), (), remote_failure),
            ),
            patch(
                "gipler.git_integration._read_file_list_observation",
                side_effect=fake_file_list,
            ),
        ):
            observed = observe_git_status_files(repo)

        self.assertIs(observed.failure, file_failure)
        self.assertEqual(
            [warning.code for warning in observed.warnings],
            ["GIT_REMOTE_QUERY_FAILED"],
        )
        self.assertTrue(observed.partial)


class GuiObservationConsumerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _repo(self) -> str:
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)
        return repo

    def _fake_remote_failure(self) -> tuple[str, str]:
        real_git = shutil.which("git")
        self.assertIsNotNone(real_git)
        fake_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(fake_dir, exist_ok=True)
        fake_git = os.path.join(fake_dir, "git")
        with open(fake_git, "w", encoding="utf-8") as file:
            file.write(
                "#!/bin/sh\n"
                "case \" $* \" in\n"
                '  *" remote -v "*) echo "remote failed" >&2; exit 1 ;;\n'
                "esac\n"
                f"exec '{real_git}' \"$@\"\n"
            )
        os.chmod(fake_git, 0o755)
        return fake_dir, os.environ.get("PATH", "")

    def test_remote_failure_reaches_visible_bar_state(self):
        repo = self._repo()
        fake_dir, old_path = self._fake_remote_failure()
        os.environ["PATH"] = fake_dir + os.pathsep + old_path
        try:
            bar = GitBar(repo)
            self.addCleanup(bar.close)
            messages = []
            bar.message.connect(messages.append)

            bar.activate()

            self.assertTrue(_wait_until(lambda: bar.observation is not None))
            self.assertEqual(
                bar.observation.failure.code, "GIT_REMOTE_QUERY_FAILED"
            )
            self.assertTrue(bar.observation.partial)
            self.assertIn(
                "No se pudieron consultar los remotos Git.", messages
            )
            self.assertIn(
                "No se pudieron consultar los remotos Git.",
                bar.context_label.text(),
            )
            self.assertNotIn("sin remoto", bar.context_label.text())
        finally:
            os.environ["PATH"] = old_path

    def test_no_remote_is_not_reported_as_remote_failure(self):
        repo = self._repo()
        bar = GitBar(repo)
        self.addCleanup(bar.close)
        messages = []
        bar.message.connect(messages.append)

        bar.activate()

        self.assertTrue(_wait_until(lambda: bar.observation is not None))
        self.assertIsNone(bar.observation.failure)
        self.assertFalse(bar.observation.partial)
        self.assertEqual(messages, [])
        self.assertIn("sin remoto", bar.context_label.text())


if __name__ == "__main__":
    unittest.main()
