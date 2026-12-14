"""Presentation helpers for stable error semantics.

Domain exceptions keep their type and code. This module decides how a message
is shown. It never inspects exception text to infer the error identity.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from gipler.git_contracts import GitSeverity

if TYPE_CHECKING:
    from gipler.git_presentation import GitPresentation

_DEFAULT_ERROR_MESSAGE = (
    "Se produjo un error inesperado. Consulte el detalle técnico."
)

_ERROR_MESSAGES = {
    "ENGINE_ERROR": "El motor no pudo completar la operación.",
    "VALIDATION_ERROR": "Los datos no son válidos para completar la operación.",
    "NOT_FOUND": "No se encontró el recurso solicitado.",
    "CONFLICT": "La operación entra en conflicto con el estado actual.",
    "STALE_REVISION": (
        "La información cambió desde la última revisión. Actualice y vuelva "
        "a intentarlo."
    ),
    "UNAVAILABLE": "Un recurso necesario no está disponible.",
    "UNAUTHORIZED": "La operación no está autorizada.",
    "OPERATION_CANCELLED": "La operación fue cancelada.",
    "BLOCKED": "La operación está bloqueada por una condición de seguridad.",
    "EXTERNAL_FAILURE": "Un servicio o dependencia externa no respondió.",
    "CONFIGURATION_CORRUPTED": (
        "La configuración almacenada no se pudo leer o no es válida."
    ),
    "PROFILE_ERROR": "La configuración del espacio de trabajo no es válida.",
    "PROFILE_VALIDATION_ERROR": (
        "La configuración del espacio de trabajo no es válida."
    ),
    "PROFILE_LOAD_ERROR": (
        "No se pudo cargar la configuración del espacio de trabajo."
    ),
    "PROFILE_SAVE_ERROR": (
        "No se pudo guardar la configuración del espacio de trabajo."
    ),
    "PROFILE_CREATE_ERROR": "No se pudo crear el espacio de trabajo.",
    "PROFILE_RENAME_ERROR": "No se pudo renombrar el espacio de trabajo.",
    "PROFILE_DELETE_ERROR": "No se pudo eliminar el espacio de trabajo.",
    "PROFILE_EXCLUSION_ERROR": "No se pudieron actualizar las exclusiones.",
    "PROFILE_MIGRATION_ERROR": (
        "No se pudo completar la migración de la configuración."
    ),
    "TECHNICAL_IO_ERROR": (
        "No se pudo completar la operación por un problema de acceso o lectura."
    ),
    "UNEXPECTED_ERROR": _DEFAULT_ERROR_MESSAGE,
}


def error_code(exc: BaseException) -> str:
    """Stable semantic code; never the exception class name as a domain code."""
    code = str(getattr(exc, "code", "") or "")
    if code:
        return code
    if isinstance(exc, OSError):
        return "TECHNICAL_IO_ERROR"
    return "UNEXPECTED_ERROR"


def error_detail(exc: BaseException) -> str:
    """Technical diagnostic retained for investigation."""
    message = str(exc)
    name = type(exc).__name__
    return f"{name}: {message}" if message else name


def error_message(
    exc: BaseException,
    messages: dict[str, str] | None = None,
) -> str:
    table = dict(_ERROR_MESSAGES)
    if messages:
        table.update(messages)
    return table.get(error_code(exc), _DEFAULT_ERROR_MESSAGE)


def error_presentation(
    exc: BaseException,
    messages: dict[str, str] | None = None,
) -> tuple[str, str]:
    return error_message(exc, messages), error_detail(exc)


def show_error(
    parent,
    title: str,
    exc: BaseException,
    *,
    messages: dict[str, str] | None = None,
) -> None:
    """Show a controlled user message and keep the technical detail available."""
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.critical(parent, title, _message_with_detail(exc, messages))


def show_warning(
    parent,
    title: str,
    exc: BaseException,
    *,
    messages: dict[str, str] | None = None,
) -> None:
    from PySide6.QtWidgets import QMessageBox

    QMessageBox.warning(parent, title, _message_with_detail(exc, messages))


def show_git_presentation(
    parent,
    presentation: "GitPresentation",
) -> None:
    """Show a localized Git presentation with technical detail separated."""
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(parent)
    icon = (
        QMessageBox.Icon.Warning
        if presentation.severity == GitSeverity.WARNING
        else QMessageBox.Icon.Critical
    )
    box.setIcon(icon)
    box.setWindowTitle(presentation.title or "Git")
    box.setText(presentation.message)
    if presentation.detail:
        box.setDetailedText(presentation.detail)
    box.setStandardButtons(QMessageBox.StandardButton.Ok)
    box.exec()


def _message_with_detail(
    exc: BaseException,
    messages: dict[str, str] | None = None,
) -> str:
    message = error_message(exc, messages)
    detail = error_detail(exc)
    return f"{message}\n\n{detail}" if detail else message
