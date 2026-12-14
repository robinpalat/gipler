"""UI language resolution, independent from regional formatting."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from PySide6.QtCore import QLocale

from gipler.config import (
    DEFAULT_UI_LANGUAGE,
    UI_LANGUAGE_ENGLISH,
    UI_LANGUAGE_SPANISH,
    UI_LANGUAGE_SYSTEM,
    VALID_UI_LANGUAGES,
    load_ui_language,
)

SOURCE_LANGUAGE = UI_LANGUAGE_SPANISH
FALLBACK_LANGUAGE = UI_LANGUAGE_ENGLISH
SUPPORTED_LANGUAGES = (UI_LANGUAGE_SPANISH, UI_LANGUAGE_ENGLISH)
NO_LOCALIZATION = "C"

_LANGUAGE_RE = re.compile(r"^[a-z]{2,3}$")
_REGION_RE = re.compile(r"^[A-Za-z]{2,4}$")


@dataclass(frozen=True)
class LanguageResolution:
    preference: str
    language: str
    locale: str
    source: str
    warnings: tuple[str, ...] = ()

    @property
    def is_source(self) -> bool:
        return self.language == SOURCE_LANGUAGE


def normalize_locale(value) -> str:
    """Return ``es_MX``-style locale text, or ``C`` for no localization."""
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.split("@", 1)[0].split(".", 1)[0].replace("-", "_")
    if not text:
        return ""
    if text.casefold() in ("c", "posix") or text.casefold().startswith("c_"):
        return NO_LOCALIZATION
    parts = [part for part in text.split("_") if part]
    if not parts:
        return ""
    language = parts[0].lower()
    if language in ("c", "posix"):
        return NO_LOCALIZATION
    if not _LANGUAGE_RE.fullmatch(language):
        return text
    if len(parts) > 1 and _REGION_RE.fullmatch(parts[1]):
        return f"{language}_{parts[1].upper()}"
    return language


def normalize_language(value) -> str:
    """Return a supported base language (``es``/``en``) or ``""``."""
    locale = normalize_locale(value)
    if not locale or locale == NO_LOCALIZATION:
        return ""
    language = locale.split("_", 1)[0].lower()
    return language if language in SUPPORTED_LANGUAGES else ""


def is_no_localization(value) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    return normalize_locale(text) == NO_LOCALIZATION


def catalog_locales(locale: str, language: str) -> tuple[str, ...]:
    """Return exact regional locale first, then the base language."""
    base = normalize_language(locale) or language
    if base not in SUPPORTED_LANGUAGES:
        return ()
    normalized = normalize_locale(locale)
    out: list[str] = []
    if (
        normalized
        and normalized != NO_LOCALIZATION
        and normalize_language(normalized) == base
    ):
        out.append(normalized)
    if base not in out:
        out.append(base)
    return tuple(out)


def _dedupe(values: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return tuple(out)


def system_locale_candidates() -> tuple[str, ...]:
    """Qt system locale choices, preserving a regional variant if possible."""
    locale = QLocale.system()
    values = [locale.name(), *locale.uiLanguages()]
    return _dedupe(values)


def environment_locale_candidates(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Read locale candidates from the process environment for CLI/TUI."""
    env = os.environ if environ is None else environ
    values: list[str] = []
    language = env.get("LANGUAGE")
    if language:
        values.extend(part for part in language.split(":") if part)
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = env.get(key)
        if value:
            values.append(value)
    return _dedupe(values)


def _resolve_system(
    candidates: Iterable[str],
) -> tuple[str, str, tuple[str, ...]]:
    """Return language, locale and warnings for system locale candidates."""
    raw = _dedupe(candidates)
    if not raw:
        return (
            FALLBACK_LANGUAGE,
            FALLBACK_LANGUAGE,
            ("system_language_missing",),
        )
    unsupported = False
    for value in raw:
        if is_no_localization(value):
            return SOURCE_LANGUAGE, NO_LOCALIZATION, ("no_localization",)
        language = normalize_language(value)
        if language:
            return language, normalize_locale(value) or language, ()
        unsupported = True
    warnings = ("unsupported_system_language",) if unsupported else ()
    return FALLBACK_LANGUAGE, FALLBACK_LANGUAGE, warnings


def resolve_ui_language(
    preference: str | None = None,
    *,
    override: str | None = None,
    environ: Mapping[str, str] | None = None,
    system_candidates: Iterable[str] | None = None,
) -> LanguageResolution:
    """Resolve the effective UI language using the approved precedence."""
    env = os.environ if environ is None else environ
    warnings: list[str] = []

    raw_preference = (
        load_ui_language() if preference is None else str(preference or "")
    ).strip().lower()
    if not raw_preference:
        raw_preference = DEFAULT_UI_LANGUAGE
    if raw_preference in VALID_UI_LANGUAGES:
        stored_preference = raw_preference
    else:
        warnings.append("invalid_ui_language")
        stored_preference = UI_LANGUAGE_SYSTEM

    override_value = override
    override_source = "override"
    if override_value is None:
        override_value = env.get("GIPLER_LANG")
        override_source = "environment"
    force_system = False
    if override_value is not None:
        raw_override = str(override_value or "").strip().lower()
        if raw_override in VALID_UI_LANGUAGES:
            if raw_override == UI_LANGUAGE_SYSTEM:
                force_system = True
            else:
                return LanguageResolution(
                    stored_preference,
                    raw_override,
                    raw_override,
                    override_source,
                    tuple(warnings),
                )
        elif normalize_language(raw_override):
            language = normalize_language(raw_override)
            return LanguageResolution(
                stored_preference,
                language,
                normalize_locale(raw_override) or language,
                override_source,
                tuple(warnings),
            )
        elif is_no_localization(raw_override):
            return LanguageResolution(
                stored_preference,
                SOURCE_LANGUAGE,
                NO_LOCALIZATION,
                override_source,
                tuple(warnings + ["no_localization"]),
            )
        elif raw_override:
            warnings.append("invalid_language_override")

    if (
        not force_system
        and stored_preference in (UI_LANGUAGE_SPANISH, UI_LANGUAGE_ENGLISH)
    ):
        return LanguageResolution(
            stored_preference,
            stored_preference,
            stored_preference,
            "preference",
            tuple(warnings),
        )

    candidates = (
        system_locale_candidates()
        if system_candidates is None
        else tuple(system_candidates)
    )
    language, locale, system_warnings = _resolve_system(candidates)
    warnings.extend(system_warnings)
    return LanguageResolution(
        stored_preference,
        language,
        locale,
        override_source if force_system else "system",
        tuple(warnings),
    )
