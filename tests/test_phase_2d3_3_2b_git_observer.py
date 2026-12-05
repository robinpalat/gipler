"""Structured Git observer tests for phase 2D.3.3.2B."""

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

from gipler.git_contracts import GitDiagnostic, GitFailure, GitObservationResult, GitSeverity
from gipler.git_integration import (
    GitError,
    GitStatus,
    git_status,
    observe_git_status,
    observe_git_status_files,
)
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


class SynchronousObserverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_empty_remotes_are_a_complete_success(self):
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)

        observed = observe_git_status(repo)

        self.assertTrue(observed.ok)
        self.assertTrue(observed.complete)
        self.assertFalse(observed.partial)
        self.assertIsNone(observed.failure)
        self.assertIsInstance(observed.status, GitStatus)
        self.assertEqual(observed.status.remotes, ())
        self.assertEqual(observed.severity, GitSeverity.INFO)

    def test_remote_failure_preserves_valid_status_as_partial(self):
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)
        failure = GitFailure(
            code="GIT_REMOTE_QUERY_FAILED",
            operation="remotes",
            severity=GitSeverity.ERROR,
        )
        with patch(
            "gipler.git_integration._read_remotes_observation",
            return_value=((), (), failure),
        ):
            observed = observe_git_status(repo)

        self.assertIsInstance(observed.status, GitStatus)
        self.assertIs(observed.failure, failure)
        self.assertTrue(observed.partial)
        self.assertFalse(observed.complete)
        self.assertFalse(observed.ok)
        self.assertIs(observed.severity, GitSeverity.ERROR)

    def test_file_list_failure_preserves_status_and_files(self):
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)
        failure = GitFailure(
            code="GIT_COMMAND_FAILED",
            operation="files_ignored",
            severity=GitSeverity.ERROR,
        )

        def fake_file_list(git, repository, args, *, phase, timeout=10):
            if phase == "files_ignored":
                return (), failure
            if phase == "files_tracked":
                return ("tracked.txt",), None
            return (), None

        with patch(
            "gipler.git_integration._read_file_list_observation",
            side_effect=fake_file_list,
        ):
            observed = observe_git_status_files(repo)

        self.assertIsInstance(observed.status, GitStatus)
        self.assertIs(observed.failure, failure)
        self.assertTrue(observed.files)
        self.assertEqual(observed.files[0].path, "tracked.txt")
        self.assertTrue(observed.partial)
        self.assertFalse(observed.ok)

    def test_missing_executable_does_not_invent_a_returncode(self):
        repo = make_repo(self.tmp.name, "repo")
        with patch("gipler.git_integration._git_executable", return_value=None):
            observed = observe_git_status(repo)

        self.assertIsNone(observed.status)
        self.assertEqual(observed.failure.code, "GIT_EXECUTABLE_MISSING")
        self.assertFalse(observed.diagnostic.started)
        self.assertIsNone(observed.diagnostic.returncode)

    def test_compatibility_wrapper_raises_structured_git_error(self):
        directory = os.path.join(self.tmp.name, "plain")
        os.makedirs(directory)
        with self.assertRaises(GitError) as caught:
            git_status(directory)

        self.assertEqual(caught.exception.code, "NOT_A_GIT_REPOSITORY")
        self.assertIsNotNone(caught.exception.diagnostic)
        self.assertEqual(caught.exception.diagnostic.phase, "detect")

    def test_partial_property_covers_secondary_failure(self):
        observed = GitObservationResult(
            repository="/repo",
            status=object(),
            failure=GitFailure(code="GIT_REMOTE_QUERY_FAILED"),
            complete=False,
        )
        self.assertTrue(observed.partial)


class QProcessObserverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _fake_git(self, extra_case: str) -> tuple[str, str]:
        real_git = shutil.which("git")
        self.assertIsNotNone(real_git)
        fake_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(fake_dir, exist_ok=True)
        fake_git = os.path.join(fake_dir, "git")
        with open(fake_git, "w", encoding="utf-8") as file:
            file.write(
                "#!/bin/sh\n"
                "case \" $* \" in\n"
                f"{extra_case}"
                "esac\n"
                f"exec '{real_git}' \"$@\"\n"
            )
        os.chmod(fake_git, 0o755)
        return fake_dir, os.environ.get("PATH", "")

    def test_snapshot_emits_complete_observation(self):
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)
        bar = GitBar(repo)
        self.addCleanup(bar.close)
        observations = []
        bar.controller.observation_ready.connect(observations.append)

        bar.activate()

        self.assertTrue(_wait_until(lambda: bool(observations)))
        observed = observations[0]
        self.assertIsInstance(observed, GitObservationResult)
        self.assertIsInstance(observed.status, GitStatus)
        self.assertTrue(observed.complete)
        self.assertIsNone(observed.failure)
        self.assertTrue(observed.files)

    def test_remote_query_failure_emits_partial_observation(self):
        repo = make_repo(self.tmp.name, "repo")
        write(os.path.join(repo, "tracked.txt"), "v1\n")
        commit_all(repo)
        fake_dir, old_path = self._fake_git(
            '  *" remote -v "*) echo "remote query failed" >&2; exit 1 ;;\n'
        )
        os.environ["PATH"] = fake_dir + os.pathsep + old_path
        try:
            bar = GitBar(repo)
            self.addCleanup(bar.close)
            observations = []
            bar.controller.observation_ready.connect(observations.append)

            bar.activate()

            self.assertTrue(_wait_until(lambda: bool(observations)))
            observed = observations[0]
            self.assertIsInstance(observed.status, GitStatus)
            self.assertEqual(observed.failure.code, "GIT_REMOTE_QUERY_FAILED")
            self.assertTrue(observed.partial)
            self.assertFalse(observed.complete)
            self.assertTrue(observed.files)
        finally:
            os.environ["PATH"] = old_path


if __name__ == "__main__":
    unittest.main()
