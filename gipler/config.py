"""Configuración de usuario (tema y preferencias de visualización).

Las rutas de comparación viven en los perfiles. Este módulo solo gestiona
las preferencias generales de la aplicación.
"""
from __future__ import annotations

from PySide6.QtCore import QSettings

ORGANIZATION = "Gipler"
APPLICATION = "Gipler"

UI_LANGUAGE_KEY = "ui_language"
UI_LANGUAGE_SYSTEM = "system"
UI_LANGUAGE_SPANISH = "es"
UI_LANGUAGE_ENGLISH = "en"
VALID_UI_LANGUAGES = frozenset(
    (UI_LANGUAGE_SYSTEM, UI_LANGUAGE_SPANISH, UI_LANGUAGE_ENGLISH)
)
DEFAULT_UI_LANGUAGE = UI_LANGUAGE_SYSTEM


def get_settings() -> QSettings:
    return QSettings(ORGANIZATION, APPLICATION)


def load_ui_language() -> str:
    """Return the stored UI language value, or ``system`` when absent."""
    value = get_settings().value(UI_LANGUAGE_KEY, DEFAULT_UI_LANGUAGE)
    text = str(value or "").strip().lower()
    return text or DEFAULT_UI_LANGUAGE


def save_ui_language(value: str) -> None:
    """Persist a validated global UI language preference."""
    text = str(value or "").strip().lower()
    if text not in VALID_UI_LANGUAGES:
        raise ValueError(f"unknown UI language: {value!r}")
    get_settings().setValue(UI_LANGUAGE_KEY, text)
