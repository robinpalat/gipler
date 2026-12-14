"""English presentation for Git and copy-operation dialogs."""

from __future__ import annotations

import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.config import save_ui_language
from gipler.i18n import install_i18n, remove_i18n
from gipler.git_integration import GitFileStatus, GitStatus, friendly_error
from gipler.gui.git_bar import GitBar
from gipler.gui.copy_safety_dialog import CopySafetyDialog
from gipler.gui.operations_dialog import OperationsDialog
from gipler.gui.operation_plan_dialog import OperationPlanDialog
from tests.helpers import make_repo

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "gipler" / "locales" / "gipler_en.ts"


class GitCopyI18nTests(unittest.TestCase):
    def setUp(self):
        save_ui_language("en")
        install_i18n(APP, preference="en", environ={})
        self.addCleanup(lambda: remove_i18n(APP))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.tmp.name, "repo")

    def test_git_status_labels_and_bar_tooltips(self):
        status = GitStatus(repository=self.repo, branch="main", staged=1, untracked=2)
        self.assertEqual(
            status.summary,
            "main · 1 staged · 2 untracked · no remote",
        )
        self.assertEqual(GitFileStatus("x", conflict=True).status_label, "Conflict")
        self.assertEqual(GitFileStatus("x", untracked=True).status_label, "New untracked")
        self.assertIn(
            "Could not authenticate",
            friendly_error("pull", "fatal: Authentication failed"),
        )
        bar = GitBar(self.repo)
        self.addCleanup(bar.close)
        self.assertTrue(
            bar.action_buttons[0].toolTip().startswith(
                "Fetch: update remote references"
            )
        )
        self.assertEqual(bar.commit_edit.placeholderText(), "Commit message…")

    def test_copy_safety_dialog_is_english(self):
        def item(index):
            return type(
                "Item",
                (),
                {
                    "key": ("ref", f"f{index}.txt"),
                    "path": f"f{index}.txt",
                    "destination_name": "ref",
                    "details": "",
                },
            )()

        dialog = CopySafetyDialog()
        self.addCleanup(dialog.close)
        dialog.set_data(
            {"safe": (item(1),), "warnings": (item(2),)},
            {("ref", "f1.txt"), ("ref", "f2.txt")},
            safe_count=1,
            warning_count=1,
        )
        self.assertEqual(dialog.windowTitle(), "Validation before copying")
        self.assertEqual(dialog.review_btn.text(), "Review")
        self.assertIn("Revalidation found", dialog.summary.text())
        self.assertEqual(dialog.tree.headerItem().text(0), "File")

    def test_operations_dialog_is_english_but_keeps_raw_summary_codes(self):
        op = type(
            "Op",
            (),
            {
                "path": "a.txt",
                "src": "master",
                "dst": "ref",
                "status": "copiable",
                "blockers": (),
            },
        )()
        dialog = OperationsDialog()
        self.addCleanup(dialog.close)
        dialog.set_operations([op])
        self.assertEqual(dialog.windowTitle(), "Operations review (preparation, not executed)")
        self.assertEqual(dialog.table.horizontalHeaderItem(0).text(), "Path")
        self.assertEqual(dialog.table.item(0, 3).text(), "Copyable")
        self.assertIn("copiable=1", dialog.summary())

    def test_operation_plan_dialog_is_english(self):
        dialog = OperationPlanDialog()
        self.addCleanup(dialog.close)
        self.assertEqual(dialog.windowTitle(), "Operations plan")
        self.assertEqual(dialog.summary.text(), "No operations plan.")
        self.assertEqual(dialog.plan_info_toggle.text(), "Plan details")
        self.assertEqual(dialog.execute_btn.text(), "Execute authorized operations")

    def test_copy_catalog_context_and_placeholders(self):
        root = ET.parse(CATALOG).getroot()
        contexts = {
            context.findtext("name"): list(context.findall("message"))
            for context in root.findall("context")
        }
        self.assertIn("Gipler.Git", contexts)
        self.assertIn("Gipler.Copy", contexts)
        for context in ("Gipler.Git", "Gipler.Copy"):
            sources = [m.findtext("source") for m in contexts[context]]
            self.assertEqual(len(sources), len(set(sources)), context)
            for message in contexts[context]:
                source = message.findtext("source") or ""
                translation = message.find("translation")
                texts = (
                    [form.text or "" for form in translation.findall("numerusform")]
                    if message.get("numerus") == "yes"
                    else [translation.text or ""]
                )
                self.assertTrue(all(text.strip() for text in texts))
                for placeholder in ("%1", "%2", "%3", "%n"):
                    if placeholder in source:
                        for text in texts:
                            self.assertIn(placeholder, text, source)
