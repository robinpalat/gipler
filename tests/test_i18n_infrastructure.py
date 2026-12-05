"""Infrastructure tests for UI language resolution and QTranslator lifecycle."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import PySide6
from PySide6.QtCore import QCoreApplication, QTranslator

from gipler.config import (
    UI_LANGUAGE_KEY,
    get_settings,
    load_ui_language,
    save_ui_language,
)
from gipler.i18n import (
    current_i18n,
    environment_locale_candidates,
    i18n_status,
    install_i18n,
    remove_i18n,
    remove_translators,
    resolve_ui_language,
)
from gipler.i18n.cli import bootstrap_cli
from gipler.i18n.translator import APP_CATALOG_DIR
from gipler.profile import create_profile, profile_path



def _lrelease() -> str | None:
    return shutil.which("pyside6-lrelease") or shutil.which("lrelease")


def _subprocess_env(**overrides) -> dict[str, str]:
    env = os.environ.copy()
    pyside_site = str(Path(PySide6.__file__).resolve().parent.parent)
    pythonpath = [pyside_site]
    if env.get("PYTHONPATH"):
        pythonpath.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(pythonpath)
    env.update(overrides)
    return env


def _make_qm(
    directory: str | Path,
    filename: str,
    language: str,
    messages: list[tuple[str, str, str]],
) -> str:
    """Create a real temporary .qm fixture; never a product catalog."""
    lrelease = _lrelease()
    if lrelease is None:
        raise unittest.SkipTest("pyside6-lrelease/lrelease is not available")
    directory = Path(directory)
    contexts: dict[str, list[tuple[str, str]]] = {}
    for context, source, translation in messages:
        contexts.setdefault(context, []).append((source, translation))
    body = []
    for context, entries in contexts.items():
        body.append(f"<context><name>{escape(context)}</name>")
        for source, translation in entries:
            body.append(
                "<message>"
                f"<source>{escape(source)}</source>"
                f"<translation>{escape(translation)}</translation>"
                "</message>"
            )
        body.append("</context>")
    ts_path = directory / f"{Path(filename).stem}.ts"
    qm_path = directory / filename
    ts_path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE TS>\n'
        f'<TS version="2.1" language="{language}">'
        + "".join(body)
        + "</TS>\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [lrelease, str(ts_path), "-qm", str(qm_path)],
        capture_output=True,
        text=True,
        env=_subprocess_env(),
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout)
    return str(qm_path)


class I18nSettingsTests(unittest.TestCase):
    def setUp(self):
        self.settings = get_settings()
        self.original = self.settings.value(UI_LANGUAGE_KEY, None)
        self.had_original = self.settings.contains(UI_LANGUAGE_KEY)

    def tearDown(self):
        if self.had_original:
            self.settings.setValue(UI_LANGUAGE_KEY, self.original)
        else:
            self.settings.remove(UI_LANGUAGE_KEY)
        self.settings.sync()

    def test_ui_language_round_trip_and_default(self):
        self.settings.remove(UI_LANGUAGE_KEY)
        self.settings.sync()
        self.assertEqual(load_ui_language(), "system")
        save_ui_language("en")
        self.assertEqual(load_ui_language(), "en")
        save_ui_language("es")
        self.assertEqual(load_ui_language(), "es")
        with self.assertRaises(ValueError):
            save_ui_language("fr")

    def test_ui_language_does_not_change_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "profiles")
            profile = create_profile("i18n profile", tmp, root=root)
            path = profile_path(profile.id, root=root)
            before = Path(path).read_bytes()
            save_ui_language("en")
            after = Path(path).read_bytes()
        self.assertEqual(before, after)
        self.assertNotIn(b"ui_language", after)


class LanguageResolutionTests(unittest.TestCase):
    def test_explicit_languages_are_stable(self):
        self.assertEqual(resolve_ui_language("es", environ={}).language, "es")
        self.assertEqual(resolve_ui_language("en", environ={}).language, "en")

    def test_system_uses_qlocale_candidates_and_regional_variant(self):
        resolution = resolve_ui_language(
            "system", environ={}, system_candidates=("es_MX", "es")
        )
        self.assertEqual(resolution.language, "es")
        self.assertEqual(resolution.locale, "es_MX")
        self.assertEqual(resolution.source, "system")

    def test_system_unsupported_falls_back_to_english(self):
        resolution = resolve_ui_language(
            "system", environ={}, system_candidates=("fr_FR",)
        )
        self.assertEqual(resolution.language, "en")
        self.assertIn("unsupported_system_language", resolution.warnings)

    def test_c_locale_means_no_localization(self):
        for locale in ("C", "POSIX"):
            resolution = resolve_ui_language(
                "system", environ={"LC_ALL": locale}, system_candidates=(locale,)
            )
            self.assertEqual(resolution.language, "es")
            self.assertEqual(resolution.locale, "C")
            self.assertIn("no_localization", resolution.warnings)

    def test_invalid_stored_value_falls_back_with_warning(self):
        settings = get_settings()
        original = settings.value(UI_LANGUAGE_KEY, None)
        had = settings.contains(UI_LANGUAGE_KEY)
        try:
            settings.setValue(UI_LANGUAGE_KEY, "fr")
            resolution = resolve_ui_language(
                environ={}, system_candidates=("en_US",)
            )
        finally:
            if had:
                settings.setValue(UI_LANGUAGE_KEY, original)
            else:
                settings.remove(UI_LANGUAGE_KEY)
        self.assertEqual(resolution.language, "en")
        self.assertIn("invalid_ui_language", resolution.warnings)

    def test_regional_override_preserves_exact_locale(self):
        resolution = resolve_ui_language(
            "system",
            override="es_MX",
            environ={},
            system_candidates=(),
        )
        self.assertEqual(resolution.language, "es")
        self.assertEqual(resolution.locale, "es_MX")
        self.assertEqual(resolution.source, "override")

    def test_environment_locale_candidates(self):
        candidates = environment_locale_candidates(
            {
                "LANGUAGE": "fr_FR:en_US",
                "LC_ALL": "es_MX.UTF-8",
                "LANG": "de_DE",
            }
        )
        self.assertEqual(candidates, ("fr_FR", "en_US", "es_MX.UTF-8", "de_DE"))


class TranslatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def tearDown(self):
        remove_i18n(self.app)

    def test_missing_catalog_does_not_prevent_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = install_i18n(
                self.app,
                preference="en",
                environ={},
                app_catalog_dir=tmp,
            )
        self.assertEqual(state.language, "en")
        self.assertEqual(state.app_catalog, "")
        self.assertIn("app_catalog_missing", state.warnings)
        self.assertEqual(self.app.translate("GiplerWindow", "Hola"), "Hola")

    def test_regional_catalog_is_preferred_over_base_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_qm(
                tmp,
                "gipler_en_US.qm",
                "en_US",
                [("GiplerWindow", "Hola", "US Hello")],
            )
            _make_qm(
                tmp,
                "gipler_en.qm",
                "en",
                [("GiplerWindow", "Hola", "Hello")],
            )
            state = install_i18n(
                self.app,
                preference="system",
                environ={},
                system_candidates=("en_US",),
                app_catalog_dir=tmp,
            )
        self.assertEqual(state.locale, "en_US")
        self.assertTrue(state.app_catalog.endswith("gipler_en_US.qm"))
        self.assertEqual(self.app.translate("GiplerWindow", "Hola"), "US Hello")

    def test_regional_catalog_falls_back_to_base_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_qm(
                tmp,
                "gipler_en.qm",
                "en",
                [("GiplerWindow", "Hola", "Hello")],
            )
            state = install_i18n(
                self.app,
                preference="system",
                environ={},
                system_candidates=("en_US",),
                app_catalog_dir=tmp,
            )
        self.assertEqual(state.locale, "en_US")
        self.assertTrue(state.app_catalog.endswith("gipler_en.qm"))
        self.assertEqual(self.app.translate("GiplerWindow", "Hola"), "Hello")

    def test_missing_qt_catalog_does_not_prevent_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = install_i18n(
                self.app,
                preference="es",
                environ={},
                app_catalog_dir=tmp,
                qt_translations_dir=tmp,
            )
            self.assertEqual(self.app.translate("QPlatformTheme", "OK"), "OK")
        self.assertEqual(state.qt_catalog, "")
        self.assertIn("qt_catalog_missing", state.warnings)

    def test_qt_then_gipler_priority_and_inverse_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_qm(
                tmp,
                "gipler_es.qm",
                "es",
                [
                    ("QPlatformTheme", "OK", "App OK"),
                    ("GiplerWindow", "Hola", "Hello"),
                ],
            )
            state = install_i18n(
                self.app,
                preference="es",
                environ={},
                app_catalog_dir=tmp,
            )
            self.assertTrue(state.qt_catalog.endswith("qtbase_es.qm"))
            self.assertTrue(state.app_catalog.endswith("gipler_es.qm"))
            self.assertEqual(len(state.translators), 2)
            self.assertEqual(self.app.translate("QPlatformTheme", "OK"), "App OK")
            self.assertEqual(self.app.translate("GiplerWindow", "Hola"), "Hello")
            self.assertEqual(
                self.app.translate("QPlatformTheme", "Cancel"),
                "Cancelar",
            )

            app_translator = state.translators[-1]
            qt_translator = state.translators[0]
            self.app.removeTranslator(app_translator)
            self.assertEqual(
                self.app.translate("QPlatformTheme", "OK"),
                "Aceptar",
            )
            self.app.removeTranslator(qt_translator)
            self.assertEqual(self.app.translate("QPlatformTheme", "OK"), "OK")

    def test_remove_translators_uses_reverse_order(self):
        class FakeApp:
            def __init__(self):
                self.calls = []

            def removeTranslator(self, translator):
                self.calls.append(translator)
                return True

        first = QTranslator()
        second = QTranslator()
        fake = FakeApp()
        removed = remove_translators(fake, (first, second))
        self.assertEqual(removed, (second, first))
        self.assertEqual(fake.calls, [second, first])

    def test_catalog_loading_is_independent_of_cwd(self):
        with tempfile.TemporaryDirectory() as catalog_tmp:
            with tempfile.TemporaryDirectory() as other_cwd:
                _make_qm(
                    catalog_tmp,
                    "gipler_en.qm",
                    "en",
                    [("GiplerWindow", "Hola", "Hello")],
                )
                old_cwd = os.getcwd()
                self.addCleanup(os.chdir, old_cwd)
                os.chdir(other_cwd)
                with patch(
                    "gipler.i18n.translator.APP_CATALOG_DIR",
                    Path(catalog_tmp),
                ):
                    state = install_i18n(
                        self.app,
                        preference="en",
                        environ={},
                    )
        self.assertTrue(state.app_catalog.endswith("gipler_en.qm"))
        self.assertEqual(self.app.translate("GiplerWindow", "Hola"), "Hello")

    def test_installing_twice_reuses_the_application(self):
        bootstrap_cli(["--lang", "es"])
        second = bootstrap_cli(["--lang", "en"])
        self.assertIs(QCoreApplication.instance(), self.app)
        self.assertEqual(second.language, "en")
        self.assertEqual(i18n_status(self.app)["language"], "en")

    def test_status_reports_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            _make_qm(
                tmp,
                "gipler_en.qm",
                "en",
                [("GiplerWindow", "Hola", "Hello")],
            )
            install_i18n(
                self.app,
                preference="en",
                environ={},
                app_catalog_dir=tmp,
            )
            status = i18n_status(self.app)
        self.assertTrue(status["installed"])
        self.assertEqual(status["language"], "en")
        self.assertTrue(str(status["app_catalog"]).endswith("gipler_en.qm"))


class StartupTests(unittest.TestCase):
    def test_cli_bootstrap_does_not_import_qt_widgets_or_require_qpa(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = _subprocess_env(
                HOME=tmp,
                XDG_CONFIG_HOME=os.path.join(tmp, ".config"),
                QT_QPA_PLATFORM="not-a-valid-qpa-plugin",
                PYTHONPATH=os.pathsep.join(
                    [str(Path(PySide6.__file__).resolve().parent.parent), str(root)]
                ),
            )
            script = (
                "import sys\n"
                "from gipler.i18n.cli import bootstrap_cli\n"
                "state = bootstrap_cli(['--lang', 'en'])\n"
                "assert state.language == 'en'\n"
                "assert 'PySide6.QtWidgets' not in sys.modules\n"
                "print('ok')\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)

    def test_tui_entrypoint_does_not_require_qpa(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = _subprocess_env(
                HOME=tmp,
                XDG_CONFIG_HOME=os.path.join(tmp, ".config"),
                QT_QPA_PLATFORM="not-a-valid-qpa-plugin",
                PYTHONPATH=os.pathsep.join(
                    [str(Path(PySide6.__file__).resolve().parent.parent), str(root)]
                ),
            )
            script = (
                "from gipler.tui import main\n"
                "raise SystemExit(main(['--lang', 'en', '--help']))\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--lang", result.stdout)

    def test_gui_create_application_installs_i18n_before_windows(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = _subprocess_env(
                HOME=tmp,
                XDG_CONFIG_HOME=os.path.join(tmp, ".config"),
                QT_QPA_PLATFORM="offscreen",
                PYTHONPATH=os.pathsep.join(
                    [str(Path(PySide6.__file__).resolve().parent.parent), str(root)]
                ),
            )
            script = (
                "from gipler.gui.main_window import create_application\n"
                "from gipler.i18n import current_i18n\n"
                "app = create_application()\n"
                "state = current_i18n(app)\n"
                "assert state is not None\n"
                "assert state.language in ('es', 'en')\n"
                "print('ok')\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout)


class PackagingConfigurationTests(unittest.TestCase):
    def test_catalog_patterns_are_declared(self):
        root = Path(__file__).resolve().parents[1]
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        package_data = project["tool"]["setuptools"]["package-data"]["gipler"]
        self.assertIn("locales/*.qm", package_data)
        excluded = project["tool"]["setuptools"]["exclude-package-data"]["gipler"]
        self.assertIn("locales/*.ts", excluded)
        manifest = (root / "MANIFEST.in").read_text(encoding="utf-8")
        self.assertIn("include gipler/locales/*.ts", manifest)
        self.assertIn("include gipler/locales/*.qm", manifest)

    def test_default_catalog_dir_is_absolute_and_outside_cwd(self):
        self.assertTrue(APP_CATALOG_DIR.is_absolute())
        self.assertNotEqual(APP_CATALOG_DIR, Path.cwd() / "locales")
