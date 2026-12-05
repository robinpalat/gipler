"""Git operation errors use stable codes, not presentable message text."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.git_integration import (
    AUTHENTICATION_ERROR_CODES,
    GitOperationResult,
    friendly_error,
    friendly_error_info,
)
from gipler.gui.git_bar import GitBar


APP = QApplication.instance() or QApplication([])


class FriendlyErrorInfoTests(unittest.TestCase):
    def test_authentication_failures_have_stable_codes(self):
        code, message = friendly_error_info(
            "pull", "fatal: Authentication failed for ..."
        )
        self.assertEqual(code, "AUTHENTICATION_FAILED")
        self.assertIn(code, AUTHENTICATION_ERROR_CODES)
        self.assertIn("autenticar", message)

        ssh_code, ssh_message = friendly_error_info(
            "fetch", "Permission denied (publickey)."
        )
        self.assertEqual(ssh_code, "SSH_AUTHENTICATION_FAILED")
        self.assertIn(ssh_code, AUTHENTICATION_ERROR_CODES)
        self.assertIn("SSH", ssh_message)

    def test_existing_friendly_error_message_contract_is_preserved(self):
        code, message = friendly_error_info(
            "push", "! [rejected] main -> main (non-fast-forward)"
        )
        self.assertEqual(code, "PUSH_REJECTED")
        self.assertEqual(
            friendly_error(
                "push", "! [rejected] main -> main (non-fast-forward)"
            ),
            message,
        )

    def test_connection_failure_is_not_authentication(self):
        code, _message = friendly_error_info(
            "fetch", "fatal: unable to access ... Could not resolve host"
        )
        self.assertEqual(code, "REMOTE_CONNECTION_FAILED")
        self.assertNotIn(code, AUTHENTICATION_ERROR_CODES)


class GitBarAuthenticationHintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)
        self.bar = GitBar(self.repo)
        self.addCleanup(self.bar.close)

    def _finish(self, message: str, code: str, *, https: bool = True):
        self.bar._status = SimpleNamespace(uses_https_remote=https)
        messages = []
        slot = messages.append
        self.bar.message.connect(slot)
        with (
            patch.object(self.bar, "refresh_status"),
            patch("gipler.gui.git_bar.QMessageBox.warning"),
        ):
            self.bar._on_operation_finished(
                GitOperationResult(
                    kind="push",
                    repository=self.repo,
                    ok=False,
                    message=message,
                    code=code,
                )
            )
        self.bar.message.disconnect(slot)
        return messages

    def test_https_hint_depends_on_authentication_code(self):
        messages = self._finish(
            "texto de error completamente distinto",
            "AUTHENTICATION_FAILED",
        )
        self.assertTrue(any("El remoto usa HTTPS" in text for text in messages))

    def test_ssh_authentication_code_also_gets_https_hint(self):
        messages = self._finish(
            "mensaje sin la palabra clave histórica",
            "SSH_AUTHENTICATION_FAILED",
        )
        self.assertTrue(any("El remoto usa HTTPS" in text for text in messages))

    def test_historical_spanish_fragment_does_not_trigger_hint(self):
        messages = self._finish(
            "No se pudo autenticar con el remoto.",
            "GIT_COMMAND_FAILED",
        )
        self.assertFalse(any("El remoto usa HTTPS" in text for text in messages))

    def test_https_hint_is_not_added_for_non_https_remote(self):
        messages = self._finish(
            "authentication failed",
            "AUTHENTICATION_FAILED",
            https=False,
        )
        self.assertFalse(any("El remoto usa HTTPS" in text for text in messages))


class GitPresentationI18nTests(unittest.TestCase):
    def setUp(self):
        from gipler.config import save_ui_language
        from gipler.i18n import install_i18n, remove_i18n

        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        self.addCleanup(lambda: remove_i18n(APP))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.repo)

    def test_git_status_and_file_labels_are_english(self):
        from gipler.git_integration import GitFileStatus, GitStatus

        status = GitStatus(
            repository=self.repo,
            branch="main",
            staged=1,
            modified=2,
            untracked=3,
        )
        self.assertEqual(
            status.summary,
            "main · 1 staged · 2 modified · 3 untracked · no remote",
        )
        self.assertEqual(
            GitFileStatus("x", conflict=True).status_label,
            "Conflict",
        )
        self.assertEqual(
            GitFileStatus("x", untracked=True).status_label,
            "New untracked",
        )
        self.assertEqual(
            GitFileStatus("x", tracked_clean=True).status_label,
            "Tracked clean",
        )

    def test_git_bar_tooltips_and_commit_placeholder_are_english(self):
        bar = GitBar(self.repo)
        self.addCleanup(bar.close)
        tooltips = [button.toolTip() for button in bar.action_buttons]
        self.assertTrue(tooltips[0].startswith("Fetch: update remote references"))
        self.assertTrue(tooltips[1].startswith("Pull --ff-only:"))
        self.assertTrue(tooltips[2].startswith("Push:"))
        self.assertEqual(bar.commit_edit.placeholderText(), "Commit message…")

    def test_friendly_error_is_localized(self):
        from gipler.git_integration import friendly_error

        self.assertIn(
            "Could not authenticate",
            friendly_error("pull", "fatal: Authentication failed for ..."),
        )


if __name__ == "__main__":
    unittest.main()
