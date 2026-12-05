"""Phase 1 i18n regression tests: stable identifiers vs visible labels."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.format_distribution import (
    NO_EXTENSION_KEY,
    NO_EXTENSION_LABEL,
    build_distribution,
    display_extension,
)
from gipler.gui.comparison_view import ComparisonPanel
from gipler.gui.error_presentation import error_code
from gipler.gui.inspector import Inspector
from gipler.gui.roles import MASTER, REFERENCE
from gipler.copy_preflight import GROUP_ATTRIBUTES, GROUP_PERMISSIONS, analyze_copy
from gipler.report import Row, RowMeta
from gipler_engine.contracts.errors import ValidationError


app = QApplication.instance() or QApplication([])


class RowIdentityTests(unittest.TestCase):
    def test_missing_owner_and_destination_are_empty_not_labels(self):
        row = Row("a.txt", None, None, "identical", "n/a", [])
        self.assertEqual(row.owner, "")
        self.assertEqual(row.destination, "")
        self.assertFalse(row.has_owner)
        self.assertFalse(row.has_destination)
        self.assertEqual(row.owner_label, "sin determinar")
        self.assertEqual(row.destination_label, "sin determinar")

    def test_real_values_are_preserved(self):
        row = Row("a.txt", "Reference A", "ref-a", "identical", "n/a", [])
        self.assertTrue(row.has_owner)
        self.assertTrue(row.has_destination)
        self.assertEqual(row.owner_label, "Reference A")
        self.assertEqual(row.destination_label, "ref-a")

    def test_literal_owner_name_is_not_treated_as_absence(self):
        row = Row(
            "a.txt",
            "sin determinar",
            "sin determinar",
            "identical",
            "n/a",
            [],
        )
        self.assertEqual(row.owner, "sin determinar")
        self.assertEqual(row.destination, "sin determinar")
        self.assertTrue(row.has_owner)
        self.assertTrue(row.has_destination)

    def test_copy_policy_distinguishes_literal_owner_from_absence(self):
        from gipler.copy_policy import static_row_blockers

        literal = Row(
            "a.txt",
            "sin determinar",
            "ref",
            "new_in_dev",
            "untracked",
            [],
            selection_key=("ref", "a.txt"),
        )
        absent = Row(
            "b.txt",
            "",
            "ref",
            "new_in_dev",
            "untracked",
            [],
            selection_key=("ref", "b.txt"),
        )
        self.assertNotIn("sin_destino_o_propiedad", static_row_blockers(literal))
        self.assertIn("sin_destino_o_propiedad", static_row_blockers(absent))


class PanelRoleTests(unittest.TestCase):
    def test_role_is_independent_from_title(self):
        master = ComparisonPanel("Cualquier título", role=MASTER)
        reference = ComparisonPanel("Otro título", role=REFERENCE)
        self.assertEqual(master.role, MASTER)
        self.assertTrue(master.is_master)
        self.assertFalse(master.is_reference)
        self.assertEqual(reference.role, REFERENCE)
        self.assertFalse(reference.is_master)
        self.assertTrue(reference.is_reference)

    def test_unknown_role_is_rejected(self):
        with self.assertRaises(ValueError):
            ComparisonPanel("Título", role="dev")


class GitStatusCodeTests(unittest.TestCase):
    def test_status_codes_are_stable_and_labels_remain_presentation(self):
        from gipler.git_integration import GitFileStatus
        from gipler.report import display_axis_b

        cases = (
            (GitFileStatus("a", conflict=True), "CONFLICT"),
            (GitFileStatus("b", untracked=True), "UNTRACKED"),
            (GitFileStatus("c", tracked_clean=True), "TRACKED_CLEAN"),
            (GitFileStatus("d", staged=True, index_status="A"), "STAGED_ADDED"),
            (GitFileStatus("e", unstaged=True, worktree_status="D"), "UNSTAGED_DELETED"),
        )
        for status, expected_code in cases:
            self.assertEqual(status.status_code, expected_code)
            self.assertEqual(status.status_label, display_axis_b(expected_code))

    def test_context_labels_resolve_from_stable_codes(self):
        from gipler.gui.comparison_window import _git_axis_b_label
        from gipler.gui.selected_file_presentation import _format_state
        from gipler.report import display_axis_b

        self.assertEqual(
            _git_axis_b_label("CONFLICT"), display_axis_b("CONFLICT")
        )
        self.assertEqual(_git_axis_b_label("UNTRACKED"), "Sin seguimiento")
        self.assertEqual(
            _format_state("STAGED_AND_UNSTAGED"),
            "Preparado y con cambios pendientes",
        )
        self.assertEqual(_format_state("TRACKED_CLEAN"), "Sin cambios")


class MetadataSchemaTests(unittest.TestCase):
    def test_inspector_metadata_is_neutral(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.txt")
            with open(path, "w", encoding="utf-8") as file:
                file.write("hello")
            meta = Inspector._meta(path)
            self.assertTrue(meta["exists"])
            self.assertEqual(meta["kind"], "file")
            self.assertEqual(meta["size"], 5)
            self.assertIsInstance(meta["mode"], int)
            self.assertIsInstance(meta["executable"], bool)
            self.assertIsInstance(meta["mtime"], float)
            self.assertEqual(meta["hash_state"], "available")
            self.assertTrue(meta["sha256"])
            self.assertNotIn("existe", meta)
            self.assertNotIn("tamaño", meta)
            self.assertNotIn("fecha_hora", meta)
            self.assertIn("Existe", Inspector._fmt(meta))

    def test_missing_metadata_uses_availability_code(self):
        meta = Inspector._meta("/definitely/missing/path")
        self.assertFalse(meta["exists"])
        self.assertEqual(meta["availability"], "missing")
        self.assertNotIn("existe", meta)

    def test_unreadable_hash_has_explicit_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.txt")
            with open(path, "w", encoding="utf-8") as file:
                file.write("hello")
            with patch("builtins.open", side_effect=OSError("denied")):
                meta = Inspector._meta(path)
            self.assertNotIn("sha256", meta)
            self.assertEqual(meta["hash_state"], "unreadable")
            self.assertIn("No se pudo leer", Inspector._fmt(meta))


class SelectedFileMetadataRenderingTests(unittest.TestCase):
    def test_availability_codes_are_rendered_as_labels(self):
        from gipler.gui.selected_file_presentation import _physical_lines

        self.assertEqual(_physical_lines({"exists": False, "availability": "no_location"}), ["Sin ubicación"])
        self.assertEqual(_physical_lines({"exists": False, "availability": "no_destination"}), ["Sin destino"])
        self.assertEqual(_physical_lines({"exists": False, "availability": "missing"}), ["No existe"])

    def test_unreadable_hash_is_rendered_from_state(self):
        from gipler.gui.selected_file_presentation import _physical_lines

        lines = _physical_lines({
            "exists": True,
            "kind": "file",
            "size": 5,
            "mode": 0o644,
            "executable": False,
            "mtime": 0,
            "hash_state": "unreadable",
        })
        self.assertIn("No se pudo leer", " · ".join(lines))

    def test_neutral_metadata_renders_without_spanish_keys(self):
        from gipler.gui.selected_file_presentation import _physical_lines

        lines = _physical_lines({
            "exists": True,
            "kind": "file",
            "size": 5,
            "mode": 0o644,
            "executable": False,
            "mtime": 0,
        })
        text = " · ".join(lines)
        self.assertIn("Archivo", text)
        self.assertIn("5 B", text)
        self.assertIn("Permisos", text)
        self.assertNotIn("tamaño", text)


class PermissionDecisionTests(unittest.TestCase):
    @staticmethod
    def _row(path: str, *, mode_a: int, mode_b: int, perm: str) -> Row:
        return Row(
            path,
            "Ref",
            "ref",
            "identical",
            "tracked_clean",
            [],
            perm=perm,
            selection_key=("ref", path),
            meta_a=RowMeta(exists=True, kind="file", mode=mode_a),
            meta_b=RowMeta(exists=True, kind="file", mode=mode_b),
        )

    @staticmethod
    def _op(row: Row) -> SimpleNamespace:
        return SimpleNamespace(
            path=row.path,
            destination=row.destination,
            status="identica",
            blockers=(),
        )

    def test_exec_bit_decision_uses_modes_not_perm_label(self):
        exec_row = self._row(
            "exec.txt", mode_a=0o755, mode_b=0o644, perm="etiqueta arbitraria"
        )
        mode_row = self._row(
            "mode.txt", mode_a=0o644, mode_b=0o600, perm="etiqueta arbitraria"
        )
        report = analyze_copy(
            [exec_row, mode_row],
            {exec_row.selection_key, mode_row.selection_key},
            "/unused",
            {},
            {},
            operations=[self._op(exec_row), self._op(mode_row)],
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_ATTRIBUTES]},
            {"exec.txt"},
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_PERMISSIONS]},
            {"mode.txt"},
        )

    def test_missing_mode_metadata_does_not_infer_exec_from_perm_text(self):
        row = Row(
            "legacy.txt",
            "Ref",
            "ref",
            "identical",
            "tracked_clean",
            [],
            perm="755→644 · bit ejecutable",
            selection_key=("ref", "legacy.txt"),
        )
        self.assertFalse(row.exec_bit_changed)
        report = analyze_copy(
            [row],
            {row.selection_key},
            "/unused",
            {},
            {},
            operations=[self._op(row)],
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_PERMISSIONS]},
            {"legacy.txt"},
        )


class PermissionPresentationTests(unittest.TestCase):
    def test_exec_bit_presentation_comes_from_structural_flag(self):
        from gipler.gui.selected_file_presentation import _detail_line

        row = Row(
            "exec.txt",
            "Ref",
            "ref",
            "identical",
            "tracked_clean",
            [],
            perm="755→644",
            meta_a=RowMeta(exists=True, kind="file", mode=0o755),
            meta_b=RowMeta(exists=True, kind="file", mode=0o644),
        )
        text = _detail_line(row)
        self.assertIn("755 → 644", text)
        self.assertIn("Cambió el permiso de ejecución.", text)
        self.assertNotIn("bit ejecutable", text)

    def test_ordinary_permission_difference_is_not_reported_as_exec(self):
        from gipler.gui.selected_file_presentation import _detail_line

        row = Row(
            "mode.txt",
            "Ref",
            "ref",
            "identical",
            "tracked_clean",
            [],
            perm="644→600",
            meta_a=RowMeta(exists=True, kind="file", mode=0o644),
            meta_b=RowMeta(exists=True, kind="file", mode=0o600),
        )
        text = _detail_line(row)
        self.assertIn("644 → 600", text)
        self.assertNotIn("Cambió el permiso de ejecución.", text)
        self.assertNotIn("bit ejecutable", text)


class ExtensionKeyTests(unittest.TestCase):
    def test_no_extension_uses_empty_key_and_label_is_presentation(self):
        entries = [
            SimpleNamespace(path="README", kind="file", exists=True),
            SimpleNamespace(path="a.txt", kind="file", exists=True),
        ]
        rows = build_distribution(entries, [])
        by_extension = {row.extension: row for row in rows}
        self.assertIn(NO_EXTENSION_KEY, by_extension)
        self.assertNotIn(NO_EXTENSION_LABEL, by_extension)
        self.assertEqual(display_extension(NO_EXTENSION_KEY), NO_EXTENSION_LABEL)
        self.assertEqual(display_extension(".txt"), ".txt")


class ErrorCodeTests(unittest.TestCase):
    def test_engine_errors_expose_stable_codes(self):
        error = ValidationError("invalid request")
        self.assertEqual(error.code, "VALIDATION_ERROR")
        self.assertEqual(error_code(error), "VALIDATION_ERROR")

    def test_profile_errors_expose_stable_code(self):
        from gipler.profile import ProfileError

        error = ProfileError("bad profile")
        self.assertEqual(error.code, "PROFILE_ERROR")
        self.assertEqual(error_code(error), "PROFILE_ERROR")


class TreeDirectionRoleTests(unittest.TestCase):
    def test_roles_come_from_direction_code_not_label(self):
        from gipler.gui.tree_operation_dialog import root_roles

        self.assertEqual(root_roles("MASTER_TO_REFERENCE"), ("Master", "Reference"))
        self.assertEqual(root_roles("REFERENCE_TO_MASTER"), ("Reference", "Master"))


class TreeResultStateTests(unittest.TestCase):
    def test_completed_state_is_decided_from_code(self):
        from gipler.gui.engine_tree_operations import tree_result_message

        result = SimpleNamespace(
            state="COMPLETED",
            incorporated_files=(),
            updated_files=(),
            deleted_files=(),
            created_directories=(),
            directory_results=(),
            failed_elements=(),
            blocked_elements=(),
            not_executed_elements=(),
            not_selected_elements=(),
            unchanged_elements=(),
            reconciliation_required=False,
        )
        message = tree_result_message(result)
        self.assertIn("Árbol completado", message)


if __name__ == "__main__":
    unittest.main()
