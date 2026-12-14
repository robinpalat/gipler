"""Errores controlados de CLI/TUI para perfiles defectuosos (AUD-003)."""
from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from unittest.mock import patch

from gipler.cli import main as cli_main
from gipler.profile import create_profile, profiles_root
from gipler.tui import main as tui_main


class ProfileCliErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_home = os.environ.get("HOME")
        self.old_xdg = os.environ.pop("XDG_CONFIG_HOME", None)
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(self._restore_environment)
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _restore_environment(self) -> None:
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home
        if self.old_xdg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old_xdg

    def _write_bad(self, profile_id: str = "bad000000001", text: str = "no valid = =\n") -> str:
        directory = os.path.join(profiles_root(), profile_id)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, "profile.toml")
        with open(path, "w", encoding="utf-8") as file:
            file.write(text)
        return path

    @staticmethod
    def _run_cli(args):
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = cli_main(args)
        return code, output.getvalue(), errors.getvalue()

    @staticmethod
    def _run_tui(args):
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = tui_main(args)
        return code, output.getvalue(), errors.getvalue()

    def test_profile_list_healthy(self):
        profile = create_profile("Bueno", self.work)
        code, output, errors = self._run_cli(["profile-list"])
        self.assertEqual(code, 0)
        self.assertEqual(errors, "")
        self.assertEqual(
            output,
            f"{profile.id}\tBueno\t{self.work}\n",
        )

    def test_profile_list_healthy_plus_corrupt(self):
        profile = create_profile("Bueno", self.work)
        self._write_bad()
        code, output, errors = self._run_cli(["profile-list"])
        self.assertEqual(code, 1)
        self.assertIn(profile.id, output)
        self.assertIn("bad000000001", errors)
        self.assertIn("TOML", errors)
        self.assertNotIn("Traceback", errors)

    def test_profile_list_all_corrupt(self):
        self._write_bad()
        code, output, errors = self._run_cli(["profile-list"])
        self.assertEqual(code, 2)
        self.assertEqual(output, "")
        self.assertIn("No se pudo cargar ningún perfil", errors)
        self.assertIn("bad000000001", errors)
        self.assertNotIn("Traceback", errors)

    def test_profile_list_without_profiles(self):
        code, output, errors = self._run_cli(["profile-list"])
        self.assertEqual(code, 0)
        self.assertEqual(output, "No hay perfiles.\n")
        self.assertEqual(errors, "")

    def test_profile_list_inaccessible_root(self):
        create_profile("Bueno", self.work)
        with patch(
            "gipler.profile.os.listdir",
            side_effect=PermissionError("permiso denegado"),
        ):
            code, output, errors = self._run_cli(["profile-list"])
        self.assertEqual(code, 3)
        self.assertEqual(output, "")
        self.assertIn("No se pudo acceder a la raíz", errors)
        self.assertIn("permiso denegado", errors)
        self.assertNotIn("Traceback", errors)

    def test_analyze_profile_valid(self):
        profile = create_profile("Bueno", self.work)
        code, output, errors = self._run_cli(
            ["analyze-profile", profile.id]
        )
        self.assertEqual(code, 0)
        self.assertIn("Bueno", output)
        self.assertEqual(errors, "")

    def test_analyze_profile_corrupt(self):
        self._write_bad()
        code, output, errors = self._run_cli(
            ["analyze-profile", "bad000000001"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("No se pudo analizar el perfil bad000000001", errors)
        self.assertIn("TOML", errors)
        self.assertNotIn("Traceback", errors)

    def test_analyze_profile_missing(self):
        code, output, errors = self._run_cli(
            ["analyze-profile", "missing00001"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("No se pudo analizar el perfil missing00001", errors)
        self.assertIn("no existe", errors)
        self.assertNotIn("Traceback", errors)

    def test_analyze_profile_oserror_is_controlled(self):
        with patch(
            "gipler.profile.load_profile",
            side_effect=OSError("permiso denegado"),
        ):
            code, output, errors = self._run_cli(
                ["analyze-profile", "perfil000001"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("No se pudo analizar el perfil perfil000001", errors)
        self.assertIn("permiso denegado", errors)
        self.assertNotIn("Traceback", errors)

    def test_profile_list_unexpected_listing_oserror_is_controlled(self):
        with patch(
            "gipler.profile.list_profiles",
            side_effect=OSError("permiso denegado"),
        ):
            code, output, errors = self._run_cli(["profile-list"])
        self.assertEqual(code, 3)
        self.assertEqual(output, "")
        self.assertIn("No se pudo acceder a la raíz", errors)
        self.assertIn("permiso denegado", errors)
        self.assertNotIn("Traceback", errors)

    def test_tui_valid(self):
        profile = create_profile("Bueno", self.work)
        code, output, errors = self._run_tui(
            ["--profile", profile.id, "--demo"]
        )
        self.assertEqual(code, 0)
        self.assertIn("Bueno", output)
        self.assertEqual(errors, "")

    def test_cli_tui_subcommand_valid(self):
        profile = create_profile("Bueno", self.work)
        code, output, errors = self._run_cli(
            ["tui", "--profile", profile.id, "--demo"]
        )
        self.assertEqual(code, 0)
        self.assertIn("Bueno", output)
        self.assertEqual(errors, "")

    def test_tui_oserror_is_controlled(self):
        with patch(
            "gipler.tui.load_profile",
            side_effect=OSError("permiso denegado"),
        ):
            code, output, errors = self._run_tui(
                ["--profile", "perfil000001", "--demo"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("No se pudo cargar el perfil perfil000001", errors)
        self.assertIn("permiso denegado", errors)
        self.assertNotIn("Traceback", errors)

    def test_tui_corrupt(self):
        self._write_bad()
        code, output, errors = self._run_tui(
            ["--profile", "bad000000001", "--demo"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("No se pudo cargar el perfil bad000000001", errors)
        self.assertIn("TOML", errors)
        self.assertNotIn("Traceback", errors)

    def test_cli_tui_subcommand_corrupt(self):
        self._write_bad()
        code, output, errors = self._run_cli(
            ["tui", "--profile", "bad000000001", "--demo"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("No se pudo cargar el perfil bad000000001", errors)
        self.assertIn("TOML", errors)
        self.assertNotIn("Traceback", errors)

    def test_tui_missing(self):
        code, output, errors = self._run_tui(
            ["--profile", "missing00001", "--demo"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(output, "")
        self.assertIn("No se pudo cargar el perfil missing00001", errors)
        self.assertIn("no existe", errors)
        self.assertNotIn("Traceback", errors)

    def test_unexpected_analyze_error_is_not_hidden(self):
        profile = create_profile("Bueno", self.work)
        with patch(
            "gipler.profile.load_profile",
            side_effect=RuntimeError("fallo inesperado"),
        ):
            with self.assertRaisesRegex(RuntimeError, "fallo inesperado"):
                cli_main(["analyze-profile", profile.id])

    def test_unexpected_tui_error_is_not_hidden(self):
        profile = create_profile("Bueno", self.work)
        with patch(
            "gipler.tui.load_profile",
            side_effect=RuntimeError("fallo inesperado"),
        ):
            with self.assertRaisesRegex(RuntimeError, "fallo inesperado"):
                tui_main(["--profile", profile.id, "--demo"])


if __name__ == "__main__":
    unittest.main()
