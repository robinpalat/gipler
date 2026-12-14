"""Minimal QtCore-only bootstrap for CLI and TUI entry points."""

from __future__ import annotations

import sys

from PySide6.QtCore import QCoreApplication

from .locale import environment_locale_candidates
from .translator import I18nState, install_i18n

_CLI_APP: QCoreApplication | None = None


def extract_language_override(argv: list[str] | None = None) -> str | None:
    """Find ``--lang`` before argparse is built, so help can be translated."""
    args = list(sys.argv[1:] if argv is None else argv)
    for index, arg in enumerate(args):
        if arg == "--lang" and index + 1 < len(args):
            return args[index + 1]
        if arg.startswith("--lang="):
            return arg.split("=", 1)[1]
    return None


def bootstrap_cli(
    argv: list[str] | None = None,
    *,
    app_catalog_dir=None,
    qt_translations_dir=None,
) -> I18nState:
    """Create/reuse a QCoreApplication and install the shared catalogs."""
    global _CLI_APP

    app = QCoreApplication.instance()
    if app is None:
        app = QCoreApplication([])
        app.setApplicationName("Gipler")
        _CLI_APP = app
    return install_i18n(
        app,
        override=extract_language_override(argv),
        system_candidates=environment_locale_candidates(),
        app_catalog_dir=app_catalog_dir,
        qt_translations_dir=qt_translations_dir,
    )
