"""Gipler internationalization infrastructure.

This package only manages UI language selection and QTranslator lifetime. It
does not contain domain identifiers, profile settings, or translated text.
"""

from .locale import (
    FALLBACK_LANGUAGE,
    NO_LOCALIZATION,
    SOURCE_LANGUAGE,
    SUPPORTED_LANGUAGES,
    LanguageResolution,
    catalog_locales,
    environment_locale_candidates,
    normalize_language,
    normalize_locale,
    resolve_ui_language,
    system_locale_candidates,
)
from .translator import (
    APP_CATALOG_DIR,
    I18nState,
    current_i18n,
    i18n_status,
    install_i18n,
    remove_i18n,
    remove_translators,
)

__all__ = [
    "APP_CATALOG_DIR",
    "FALLBACK_LANGUAGE",
    "I18nState",
    "LanguageResolution",
    "NO_LOCALIZATION",
    "SOURCE_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "catalog_locales",
    "current_i18n",
    "environment_locale_candidates",
    "i18n_status",
    "install_i18n",
    "normalize_language",
    "normalize_locale",
    "remove_i18n",
    "remove_translators",
    "resolve_ui_language",
    "system_locale_candidates",
]
