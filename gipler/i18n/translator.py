"""Central QTranslator lifecycle for Gipler.

Only QtCore is used here so CLI/TUI startup does not depend on QtWidgets or a
QPA platform plugin.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QTranslator

from .locale import (
    NO_LOCALIZATION,
    LanguageResolution,
    catalog_locales,
    resolve_ui_language,
)

LOGGER = logging.getLogger(__name__)

APP_CATALOG_DIR = Path(__file__).resolve().parent.parent / "locales"
STATE_ATTRIBUTE = "_gipler_i18n_state"


@dataclass(frozen=True)
class I18nState:
    preference: str
    language: str
    locale: str
    source: str
    app_catalog: str = ""
    qt_catalog: str = ""
    warnings: tuple[str, ...] = ()
    translators: tuple[QTranslator, ...] = ()

    @property
    def effective_language(self) -> str:
        return self.language

    @property
    def is_source_language(self) -> bool:
        return self.language == "es" and not self.app_catalog

    @property
    def translated(self) -> bool:
        return bool(self.translators)


def current_i18n(
    app: QCoreApplication | None = None,
) -> I18nState | None:
    app = app or QCoreApplication.instance()
    if app is None:
        return None
    state = getattr(app, STATE_ATTRIBUTE, None)
    return state if isinstance(state, I18nState) else None


def remove_translators(
    app: QCoreApplication,
    translators: tuple[QTranslator, ...],
) -> tuple[QTranslator, ...]:
    """Remove translators in reverse installation order."""
    removed: list[QTranslator] = []
    for translator in reversed(translators):
        app.removeTranslator(translator)
        removed.append(translator)
    return tuple(removed)


def remove_i18n(
    app: QCoreApplication | None = None,
) -> I18nState | None:
    app = app or QCoreApplication.instance()
    if app is None:
        return None
    state = current_i18n(app)
    if state is None:
        return None
    remove_translators(app, state.translators)
    setattr(app, STATE_ATTRIBUTE, None)
    return state


def _catalog_candidates(
    directory: str | Path,
    prefix: str,
    locales: tuple[str, ...],
) -> list[Path]:
    base = Path(directory)
    return [base / f"{prefix}{locale}.qm" for locale in locales]


def _load_catalog(
    translator: QTranslator,
    directory: str | Path,
    prefix: str,
    locales: tuple[str, ...],
    warnings: list[str],
):
    for path in _catalog_candidates(directory, prefix, locales):
        if not path.is_file():
            continue
        if translator.load(str(path)):
            return str(path)
        warnings.append(f"catalog_load_failed:{path}")
    return ""


def _qt_translations_dir() -> str:
    return QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)


def install_i18n(
    app: QCoreApplication,
    *,
    preference: str | None = None,
    override: str | None = None,
    environ=None,
    system_candidates=None,
    app_catalog_dir: str | Path | None = None,
    qt_translations_dir: str | Path | None = None,
) -> I18nState:
    """Resolve the language and install Qt then Gipler translators."""
    remove_i18n(app)
    resolution: LanguageResolution = resolve_ui_language(
        preference,
        override=override,
        environ=environ,
        system_candidates=system_candidates,
    )
    warnings = list(resolution.warnings)
    locales = catalog_locales(resolution.locale, resolution.language)
    app_dir = Path(app_catalog_dir) if app_catalog_dir is not None else APP_CATALOG_DIR
    qt_dir_value = (
        str(qt_translations_dir)
        if qt_translations_dir is not None
        else _qt_translations_dir()
    )
    qt_dir = Path(qt_dir_value) if qt_dir_value else None

    translators: list[QTranslator] = []
    qt_catalog = ""
    app_catalog = ""

    if resolution.locale != NO_LOCALIZATION and locales:
        if resolution.language == "es":
            qt_translator = QTranslator()
            if qt_dir is None:
                warnings.append("qt_translations_path_missing")
            else:
                qt_catalog = _load_catalog(
                    qt_translator, qt_dir, "qtbase_", locales, warnings
                )
            if qt_catalog:
                if app.installTranslator(qt_translator):
                    translators.append(qt_translator)
                else:
                    warnings.append("qt_translator_install_failed")
            else:
                warnings.append("qt_catalog_missing")

        app_translator = QTranslator()
        app_catalog = _load_catalog(
            app_translator, app_dir, "gipler_", locales, warnings
        )
        if app_catalog:
            if app.installTranslator(app_translator):
                translators.append(app_translator)
            else:
                warnings.append("app_translator_install_failed")
        elif resolution.language == "en":
            warnings.append("app_catalog_missing")

    state = I18nState(
        preference=resolution.preference,
        language=resolution.language,
        locale=resolution.locale,
        source=resolution.source,
        app_catalog=app_catalog,
        qt_catalog=qt_catalog,
        warnings=tuple(dict.fromkeys(warnings)),
        translators=tuple(translators),
    )
    setattr(app, STATE_ATTRIBUTE, state)
    for warning in state.warnings:
        LOGGER.warning("i18n: %s", warning)
    return state


def i18n_status(app: QCoreApplication | None = None) -> dict:
    """Return a simple diagnostic snapshot without exposing Qt objects."""
    state = current_i18n(app)
    if state is None:
        return {"installed": False}
    return {
        "installed": True,
        "preference": state.preference,
        "language": state.language,
        "locale": state.locale,
        "source": state.source,
        "app_catalog": os.fspath(state.app_catalog) if state.app_catalog else "",
        "qt_catalog": os.fspath(state.qt_catalog) if state.qt_catalog else "",
        "warnings": state.warnings,
    }
