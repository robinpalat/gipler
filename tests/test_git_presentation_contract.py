"""Contract checks for the frozen 2D.3.3.3B Git presentation table."""

from __future__ import annotations

import csv
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "docs/architecture/i18n/I18N_PHASE_2D3_3_3B_CODE_TABLE.csv"
CONTRACT = ROOT / "docs/architecture/i18n/I18N_PHASE_2D3_3_3B_PRESENTATION_CONTRACT.md"

REQUIRED_COLUMNS = (
    "code",
    "classification",
    "severity",
    "message_es",
    "message_en",
    "parameters",
    "qt_context",
    "detail_required",
    "fallback",
    "producer",
    "classification_debt",
    "notes",
    "source_refs",
)

EXPECTED_CLASSIFICATIONS = {
    "GIT_OK": "not_applicable",
    "GIT_WARNING": "reserved",
    "GIT_EXECUTABLE_MISSING": "active_dedicated",
    "GIT_TIMEOUT": "active_dedicated",
    "NOT_A_GIT_REPOSITORY": "active_dedicated",
    "GIT_SAFE_DIRECTORY": "active_dedicated",
    "AUTHENTICATION_FAILED": "active_dedicated",
    "SSH_AUTHENTICATION_FAILED": "active_dedicated",
    "REMOTE_CONNECTION_FAILED": "active_dedicated",
    "PULL_NOT_FAST_FORWARD": "active_dedicated",
    "PULL_LOCAL_CHANGES": "active_dedicated",
    "PULL_NO_UPSTREAM": "active_dedicated",
    "PUSH_REJECTED": "active_dedicated",
    "PUSH_NO_UPSTREAM": "active_dedicated",
    "GIT_CONFLICT": "active_dedicated",
    "STAGE_FAILED": "active_dedicated",
    "UNSTAGE_FAILED": "active_dedicated",
    "COMMIT_NOTHING_STAGED": "active_dedicated",
    "COMMIT_MESSAGE_EMPTY": "active_dedicated",
    "COMMIT_IDENTITY_MISSING": "active_dedicated",
    "GIT_PRECONDITION_FAILED": "active_generic",
    "GIT_REMOTE_QUERY_FAILED": "active_dedicated",
    "GIT_COMMAND_FAILED": "active_generic",
    "GIT_PERMISSION_DENIED": "reserved",
    "GIT_DISCARD_FAILED": "reserved",
    "GIT_UNKNOWN": "reserved",
    "GIT_UNSTAGE_FAILED": "invalid_alias",
}

ACTIVE = frozenset({"active_dedicated", "active_generic"})
PLACEHOLDER = re.compile(r"%(?:n|\d+)")


def _rows() -> list[dict[str, str]]:
    with TABLE.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


class GitPresentationContractTests(unittest.TestCase):
    def setUp(self):
        self.rows = _rows()
        self.by_code = {row["code"]: row for row in self.rows}

    def test_table_has_all_frozen_codes_once(self):
        self.assertEqual(len(self.rows), 27)
        self.assertEqual(len(self.by_code), 27)
        self.assertEqual(set(self.by_code), set(EXPECTED_CLASSIFICATIONS))
        self.assertEqual(
            {code: row["classification"] for code, row in self.by_code.items()},
            EXPECTED_CLASSIFICATIONS,
        )

    def test_table_columns_are_complete(self):
        for row in self.rows:
            self.assertEqual(tuple(row), REQUIRED_COLUMNS)
            for column in REQUIRED_COLUMNS:
                self.assertTrue(row[column].strip(), (row["code"], column))
            self.assertEqual(row["qt_context"], "Gipler.Git")

    def test_classification_counts_are_frozen(self):
        counts = {}
        for row in self.rows:
            counts[row["classification"]] = counts.get(row["classification"], 0) + 1
        self.assertEqual(
            counts,
            {
                "active_dedicated": 19,
                "active_generic": 2,
                "reserved": 4,
                "invalid_alias": 1,
                "not_applicable": 1,
            },
        )

    def test_git_ok_is_not_an_emitted_code(self):
        row = self.by_code["GIT_OK"]
        self.assertEqual(row["classification"], "not_applicable")
        self.assertIn("ok=True", row["fallback"])
        self.assertIn('code=""', row["fallback"])
        self.assertIn("ninguno", row["producer"])

    def test_warning_is_reserved_and_not_auto_assigned(self):
        row = self.by_code["GIT_WARNING"]
        self.assertEqual(row["classification"], "reserved")
        self.assertIn("No auto-asignar", row["fallback"])
        self.assertIn("ninguno", row["producer"])
        self.assertIn("stderr", row["notes"])

    def test_discard_code_is_reserved_and_uses_fallback(self):
        row = self.by_code["GIT_DISCARD_FAILED"]
        self.assertEqual(row["classification"], "reserved")
        self.assertIn("GIT_COMMAND_FAILED", row["fallback"])
        self.assertIn("ninguno", row["producer"])
        self.assertIn("DISCARD_FAILED", row["classification_debt"])

    def test_unstage_code_has_no_alias(self):
        real = self.by_code["UNSTAGE_FAILED"]
        alias = self.by_code["GIT_UNSTAGE_FAILED"]
        self.assertEqual(real["classification"], "active_dedicated")
        self.assertEqual(alias["classification"], "invalid_alias")
        self.assertEqual(alias["fallback"], "UNSTAGE_FAILED")
        self.assertIn("UNSTAGE_FAILED", alias["notes"])

    def test_safe_directory_classification_debt_is_explicit(self):
        row = self.by_code["GIT_SAFE_DIRECTORY"]
        self.assertEqual(row["classification"], "active_dedicated")
        self.assertIn("textual", row["classification_debt"])
        self.assertIn("safe.directory", row["message_es"])
        self.assertIn("safe.directory", row["message_en"])

    def test_reserved_codes_have_no_invented_producer(self):
        for code in (
            "GIT_WARNING",
            "GIT_PERMISSION_DENIED",
            "GIT_DISCARD_FAILED",
            "GIT_UNKNOWN",
            "GIT_UNSTAGE_FAILED",
        ):
            row = self.by_code[code]
            self.assertIn(row["classification"], {"reserved", "invalid_alias"})
            self.assertIn("ninguno", row["producer"], code)

    def test_active_rows_have_messages_and_no_raw_stream_in_message(self):
        for row in self.rows:
            if row["classification"] not in ACTIVE:
                continue
            self.assertTrue(row["message_es"].strip(), row["code"])
            self.assertTrue(row["message_en"].strip(), row["code"])
            self.assertNotIn("stderr", row["message_es"].casefold(), row["code"])
            self.assertNotIn("stdout", row["message_es"].casefold(), row["code"])
            self.assertNotIn("stderr", row["message_en"].casefold(), row["code"])
            self.assertNotIn("stdout", row["message_en"].casefold(), row["code"])
            self.assertTrue(row["fallback"].strip(), row["code"])

    def test_active_placeholders_match_es_en(self):
        for row in self.rows:
            if row["classification"] not in ACTIVE:
                continue
            es = set(PLACEHOLDER.findall(row["message_es"]))
            en = set(PLACEHOLDER.findall(row["message_en"]))
            self.assertEqual(es, en, row["code"])

    def test_contract_declares_frozen_presentation(self):
        text = CONTRACT.read_text(encoding="utf-8")
        for token in (
            "class GitPresentation",
            "warnings: tuple[\"GitPresentation\", ...]",
            "Translator = Callable[[str, int], str]",
            "present_git_failure",
            "present_git_operation",
            "present_git_observation",
            "present_git_error",
            "no importa QtWidgets",
            "UNSTAGE_FAILED",
            "GIT_UNSTAGE_FAILED",
            "GIT_DISCARD_FAILED",
            "GIT_OK",
            "GIT_WARNING",
        ):
            self.assertIn(token, text)

    def test_contract_keeps_technical_detail_out_of_messages(self):
        text = CONTRACT.read_text(encoding="utf-8")
        self.assertIn("stdout`, `stderr` y `returncode` se conservan", text)
        self.assertIn("se copian por defecto", text)
        self.assertIn("nunca `str(exc)`", text)


if __name__ == "__main__":
    unittest.main()
