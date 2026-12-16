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

# Proporción del divisor de paneles de Diferencias (0-1, panel maestro).
DIFFERENCES_SPLITTER_KEY = "differences_splitter_ratio"
DEFAULT_DIFFERENCES_SPLITTER = 0.5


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


def load_differences_splitter_ratio() -> float:
    """Proporción guardada del divisor de Diferencias (por defecto 50/50)."""
    value = get_settings().value(
        DIFFERENCES_SPLITTER_KEY, DEFAULT_DIFFERENCES_SPLITTER
    )
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        return DEFAULT_DIFFERENCES_SPLITTER
    if not 0.0 < ratio < 1.0:
        return DEFAULT_DIFFERENCES_SPLITTER
    return ratio


def save_differences_splitter_ratio(ratio: float) -> None:
    """Persiste la proporción elegida por el usuario."""
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return
    if not 0.0 < value < 1.0:
        return
    get_settings().setValue(DIFFERENCES_SPLITTER_KEY, value)
