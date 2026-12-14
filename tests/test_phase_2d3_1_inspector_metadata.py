"""Inspector/TUI metadata separation and QtWidgets-free import checks."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import PySide6
from PySide6.QtWidgets import QApplication

from gipler.inspector_metadata import format_metadata, metadata_for_path
from tests.helpers import make_profile

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


def _subprocess_env(**overrides) -> dict[str, str]:
    env = os.environ.copy()
    site = str(Path(PySide6.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (site, str(ROOT), env.get("PYTHONPATH")) if part
    )
    env.update(overrides)
    return env


class SharedMetadataTests(unittest.TestCase):
    def test_extraction_preserves_neutral_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("hello")
            meta = metadata_for_path(path)
        self.assertEqual(meta["exists"], True)
        self.assertEqual(meta["kind"], "file")
        self.assertEqual(meta["size"], 5)
        self.assertIsInstance(meta["mode"], int)
        self.assertIsInstance(meta["executable"], bool)
        self.assertIsInstance(meta["mtime"], float)
        self.assertEqual(meta["hash_state"], "available")
        self.assertTrue(meta["sha256"])
        for forbidden in ("existe", "tamaño", "fecha_hora"):
            self.assertNotIn(forbidden, meta)

    def test_missing_and_unreadable_paths_keep_availability_and_hash_state(self):
        missing = metadata_for_path("/definitely/missing/path")
        self.assertEqual(missing, {"exists": False, "availability": "missing"})

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("hello")
            with patch("builtins.open", side_effect=OSError("denied")):
                meta = metadata_for_path(path)
        self.assertNotIn("sha256", meta)
        self.assertEqual(meta["hash_state"], "unreadable")

    def test_text_presentation_preserves_current_labels(self):
        meta = {
            "exists": False,
            "availability": "missing",
        }
        self.assertEqual(
            format_metadata(meta),
            "Existe: no\nDisponibilidad: No existe",
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("hello")
            rendered = format_metadata(metadata_for_path(path))
        self.assertIn("Tipo: file", rendered)
        self.assertIn("Tamaño: 5", rendered)
        self.assertIn("Permisos:", rendered)
        self.assertIn("Hash: Disponible", rendered)

    def test_translator_is_injected_without_qt_import(self):
        calls = []

        def translate(source: str) -> str:
            calls.append(source)
            return f"T:{source}"

        result = format_metadata(
            {"exists": True, "availability": "no_location"}, translate
        )
        self.assertEqual(result, "T:Existe: T:sí\nT:Disponibilidad: T:Sin ubicación")
        self.assertIn("Existe", calls)
        self.assertIn("Disponibilidad", calls)


class InspectorDelegationTests(unittest.TestCase):
    def test_inspector_static_methods_delegate_to_shared_module(self):
        from gipler.gui import inspector

        with patch(
            "gipler.gui.inspector.metadata_for_path",
            return_value={"exists": False, "availability": "missing"},
        ) as extract:
            self.assertEqual(
                inspector.Inspector._meta("x"),
                {"exists": False, "availability": "missing"},
            )
            extract.assert_called_once_with("x")
        with patch(
            "gipler.gui.inspector.format_metadata",
            return_value="<rendered>",
        ) as render:
            self.assertEqual(inspector.Inspector._fmt({}), "<rendered>")
            render.assert_called_once_with({}, inspector._tui_text)

    def test_existing_inspector_contracts_are_unchanged(self):
        from gipler.gui.inspector import Inspector

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.txt")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("hello")
            meta = Inspector._meta(path)
            self.assertEqual(meta, metadata_for_path(path))
            self.assertIn("Existe", Inspector._fmt(meta))
            self.assertIn("SHA-256", Inspector._fmt(meta))


class TuiSeparationTests(unittest.TestCase):
    def test_shared_module_imports_without_qt(self):
        script = (
            "import sys\n"
            "from gipler.inspector_metadata import metadata_for_path, format_metadata\n"
            "assert 'PySide6' not in sys.modules\n"
            "assert 'PySide6.QtWidgets' not in sys.modules\n"
            "assert format_metadata({'exists': False, 'availability': 'missing'})\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=_subprocess_env(
                QT_QPA_PLATFORM="not-a-valid-qpa-plugin",
                HOME=os.environ["HOME"],
                XDG_CONFIG_HOME=os.environ["XDG_CONFIG_HOME"],
            ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_tui_import_does_not_import_qt_widgets(self):
        script = (
            "import sys\n"
            "from gipler.tui import ProfileState\n"
            "assert 'PySide6.QtWidgets' not in sys.modules\n"
            "assert 'QApplication' not in sys.modules\n"
            "print('ok')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=_subprocess_env(
                QT_QPA_PLATFORM="not-a-valid-qpa-plugin",
                HOME=os.environ["HOME"],
                XDG_CONFIG_HOME=os.environ["XDG_CONFIG_HOME"],
            ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_tui_detail_runs_without_qpa_or_qt_widgets(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        profile, _work, _roots = make_profile(
            tmp.name,
            work_files={"a.txt": "same\n"},
            sources=[{"name": "Ref", "files": {"a.txt": "same\n"}}],
        )
        profile_id = profile.id

        script = (
            "import sys\n"
            "from gipler.profile import load_profile\n"
            "from gipler.tui import ProfileState\n"
            "assert 'PySide6.QtWidgets' not in sys.modules\n"
            "assert 'gipler.gui.inspector' not in sys.modules\n"
            "state = ProfileState(load_profile(%r))\n"
            "state.active_view = 'source:src_000000'\n"
            "detail = state.render_profile_detail()\n"
            "assert 'Ruta:' in detail\n"
            "assert 'Metadatos:' in detail\n"
            "assert 'PySide6.QtWidgets' not in sys.modules\n"
            "assert 'gipler.gui.inspector' not in sys.modules\n"
            "print('ok')\n"
        ) % profile_id
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=_subprocess_env(
                QT_QPA_PLATFORM="not-a-valid-qpa-plugin",
                HOME=os.environ["HOME"],
                XDG_CONFIG_HOME=os.environ["XDG_CONFIG_HOME"],
            ),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_no_circular_import_between_shared_inspector_and_tui(self):
        from gipler.gui.inspector import Inspector
        from gipler.tui import ProfileState
        from gipler.inspector_metadata import metadata_for_path

        self.assertIsNotNone(Inspector)
        self.assertIsNotNone(ProfileState)
        self.assertIsNotNone(metadata_for_path)


if __name__ == "__main__":
    unittest.main()
