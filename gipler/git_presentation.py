"""Shared, UI-independent presentation for Git contracts.

This module is intentionally free of QtWidgets and of runtime imports from
``gipler.git_integration``.  Callers inject a translator when they want
localized text; the default translator uses the existing ``Gipler.Git`` QtCore
context lazily.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable, Iterable, Mapping

from gipler.git_contracts import (
    GitDiagnostic,
    GitFailure,
    GitObservationResult,
    GitSeverity,
)

if TYPE_CHECKING:  # pragma: no cover - type-only, avoids a runtime cycle
    from gipler.git_integration import GitError, GitOperationResult


Translator = Callable[[str, int], str]

__all__ = [
    "GitPresentation",
    "Translator",
    "present_git_failure",
    "present_git_operation",
    "present_git_observation",
    "present_git_error",
]


@dataclass(frozen=True, slots=True)
class GitPresentation:
    code: str
    severity: GitSeverity
    title: str
    message: str
    detail: str = ""
    partial: bool = False
    warnings: tuple["GitPresentation", ...] = ()


# Source text is Spanish, matching the project source language.  The injected
# translator maps it to the selected UI language.  No catalogs are edited here.
_MESSAGES: Mapping[str, str] = {
    "GIT_EXECUTABLE_MISSING": "No se encontró el ejecutable Git en el sistema.",
    "GIT_TIMEOUT": (
        "Git no respondió en %1 segundos. "
        "La operación se detuvo sin descartar cambios."
    ),
    "NOT_A_GIT_REPOSITORY": "El directorio ya no es un repositorio Git válido.",
    "GIT_SAFE_DIRECTORY": (
        "Git rechazó el repositorio por seguridad (safe.directory). "
        "Revise la configuración de Git del usuario."
    ),
    "AUTHENTICATION_FAILED": (
        "No se pudo autenticar con el remoto. "
        "Revise sus credenciales o su agente SSH."
    ),
    "SSH_AUTHENTICATION_FAILED": (
        "No se pudo autenticar por SSH. Si la clave tiene passphrase, "
        "Gipler intenta mostrar un diálogo gráfico; también puede cargarla "
        "en ssh-agent o revisar la configuración SSH del usuario."
    ),
    "REMOTE_CONNECTION_FAILED": (
        "No se pudo conectar con el remoto. Revise la red o el remoto."
    ),
    "PULL_NOT_FAST_FORWARD": (
        "Pull detenido: la rama no puede avanzar mediante fast-forward. "
        "No se hizo merge ni se descartaron cambios."
    ),
    "PULL_LOCAL_CHANGES": (
        "Pull detenido: hay cambios locales que impiden la actualización. "
        "No se descartó ningún cambio."
    ),
    "PULL_NO_UPSTREAM": (
        "Pull detenido: la rama actual no tiene una rama remota configurada."
    ),
    "PUSH_REJECTED": (
        "Push rechazado: el remoto tiene cambios que no están en local. "
        "No se hizo merge, rebase ni reset."
    ),
    "PUSH_NO_UPSTREAM": (
        "Push detenido: la rama actual no tiene un remoto configurado."
    ),
    "GIT_CONFLICT": "La operación está bloqueada por conflictos sin resolver.",
    "STAGE_FAILED": "No se pudieron preparar los archivos seleccionados.",
    "UNSTAGE_FAILED": "No se pudieron retirar los archivos del staging.",
    "COMMIT_NOTHING_STAGED": "No hay archivos preparados para el commit.",
    "COMMIT_MESSAGE_EMPTY": "El mensaje del commit no puede estar vacío.",
    "COMMIT_IDENTITY_MISSING": (
        "Git no tiene configurado user.name o user.email. "
        "Configúrelos antes de hacer el commit."
    ),
    "GIT_PRECONDITION_FAILED": (
        "La operación Git no se puede completar en el estado actual."
    ),
    "GIT_REMOTE_QUERY_FAILED": "No se pudieron consultar los remotos Git.",
    "GIT_COMMAND_FAILED": "Git no pudo completar la operación.",
}

_ACTIVE_CODES = frozenset(_MESSAGES)
_SEVERITY: Mapping[str, GitSeverity] = {
    code: GitSeverity.ERROR for code in _MESSAGES
}
_SEVERITY["GIT_COMMAND_FAILED"] = GitSeverity.ERROR

# Only the timeout template has a positional placeholder in the frozen table.
_PARAMETER_ORDER: Mapping[str, tuple[str, ...]] = {
    "GIT_TIMEOUT": ("timeout",),
}

_SUCCESS_MESSAGES: Mapping[str, str] = {
    "fetch": "Fetch completado.",
    "pull": "Pull completado.",
    "commit": "Commit creado.",
    "push": "Push completado.",
}
_DEFAULT_SUCCESS_MESSAGE = "Operación completada."


def _command_tuple(command) -> tuple[str, ...]:
    if not command:
        return ()
    if isinstance(command, str):
        return (command,)
    try:
        return tuple(str(item) for item in command)
    except TypeError:
        return (str(command),)


def _default_translator(source: str, n: int = -1) -> str:
    try:
        from PySide6.QtCore import QCoreApplication
    except ImportError:
        return source
    return QCoreApplication.translate("Gipler.Git", source, None, n)


def _translate(
    translator: Translator | None,
    source: str,
    n: int = -1,
) -> str:
    translate = translator or _default_translator
    try:
        return translate(source, n)
    except (TypeError, ValueError):
        return source


def _safe_parameters(parameters: Mapping[str, object] | None) -> dict[str, object]:
    """Reuse GitDiagnostic's approved key/URL sanitisation."""
    return dict(GitDiagnostic(parameters=parameters or {}).parameters)


def _message_for(
    message_code: str,
    parameters: Mapping[str, object],
    translator: Translator | None,
) -> str:
    source = _MESSAGES.get(message_code, _MESSAGES["GIT_COMMAND_FAILED"])
    n = -1
    if "n" in parameters:
        try:
            n = int(parameters["n"])
        except (TypeError, ValueError):
            n = -1
    translated = _translate(translator, source, n)
    for index, key in enumerate(_PARAMETER_ORDER.get(message_code, ()), 1):
        marker = f"%{index}"
        if marker in translated and key in parameters:
            translated = translated.replace(marker, str(parameters[key]))
    return translated


def _safe_detail(
    *,
    code: str,
    failure: GitFailure | None = None,
    diagnostic: GitDiagnostic | None = None,
    parameters: Mapping[str, object] | None = None,
    stdout_chars: int = 0,
    stderr_chars: int = 0,
) -> str:
    lines = [f"code={code or 'GIT_COMMAND_FAILED'}"]
    operation = ""
    if failure is not None:
        operation = failure.operation or ""
        if failure.retryable is not None:
            lines.append(f"retryable={failure.retryable}")
    if operation:
        lines.append(f"operation={operation}")
    if diagnostic is not None:
        if diagnostic.phase:
            lines.append(f"phase={diagnostic.phase}")
        if diagnostic.returncode is not None:
            lines.append(f"returncode={diagnostic.returncode}")
        lines.append(f"started={diagnostic.started}")
        lines.append(f"timed_out={diagnostic.timed_out}")
        if diagnostic.command:
            lines.append("command=" + " ".join(diagnostic.command))
        if diagnostic.parameters:
            for key in sorted(str(item) for item in diagnostic.parameters):
                lines.append(f"parameter.{key}={diagnostic.parameters.get(key)}")
        stdout_chars = max(stdout_chars, len(diagnostic.stdout))
        stderr_chars = max(stderr_chars, len(diagnostic.stderr))
    if parameters:
        for key in sorted(str(item) for item in parameters):
            lines.append(f"parameter.{key}={parameters.get(key)}")
    if stdout_chars:
        lines.append(f"stdout_chars={stdout_chars}")
    if stderr_chars:
        lines.append(f"stderr_chars={stderr_chars}")
    return "\n".join(lines)


def _failure_presentation(
    failure: GitFailure,
    *,
    translator: Translator | None,
    parameters: Mapping[str, object] | None,
    warnings: Iterable[GitFailure],
    partial: bool = False,
) -> GitPresentation:
    original_code = str(failure.code or "")
    effective_code = original_code or "GIT_COMMAND_FAILED"
    message_code = effective_code if effective_code in _ACTIVE_CODES else "GIT_COMMAND_FAILED"
    merged = dict(failure.parameters)
    if parameters:
        merged.update(parameters)
    safe_parameters = _safe_parameters(merged)
    message = _message_for(message_code, safe_parameters, translator)
    severity = failure.severity if isinstance(failure.severity, GitSeverity) else _SEVERITY.get(
        message_code, GitSeverity.ERROR
    )
    detail = _safe_detail(
        code=effective_code,
        failure=failure,
        diagnostic=failure.diagnostic,
        parameters=safe_parameters,
    )
    if not original_code:
        detail = "code_original=<empty>\n" + detail
    warning_items: list[GitPresentation] = []
    for warning in warnings:
        if warning is failure:
            continue
        if (
            warning.code == failure.code
            and warning.operation == failure.operation
            and warning.diagnostic == failure.diagnostic
        ):
            continue
        warning_items.append(
            _failure_presentation(
                warning,
                translator=translator,
                parameters=None,
                warnings=(),
                partial=False,
            )
        )
    return GitPresentation(
        code=effective_code,
        severity=severity,
        title=_translate(translator, "Git"),
        message=message,
        detail=detail,
        partial=bool(partial),
        warnings=tuple(warning_items),
    )


def present_git_failure(
    failure: GitFailure,
    *,
    translator: Translator | None = None,
    parameters: Mapping[str, object] | None = None,
    warnings: Iterable[GitFailure] = (),
) -> GitPresentation:
    """Present a primary Git failure and independent secondary warnings."""
    return _failure_presentation(
        failure,
        translator=translator,
        parameters=parameters,
        warnings=warnings,
        partial=False,
    )


def present_git_operation(
    result: GitOperationResult,
    *,
    translator: Translator | None = None,
) -> GitPresentation:
    """Present a conventional Git operation without changing its semantics."""
    if result.ok:
        kind = result.kind or ""
        severity = result.severity if isinstance(result.severity, GitSeverity) else GitSeverity.INFO
        return GitPresentation(
            code="",
            severity=severity,
            title=_translate(translator, "Git"),
            message=_translate(
                translator,
                _SUCCESS_MESSAGES.get(kind, _DEFAULT_SUCCESS_MESSAGE),
            ),
            detail="",
        )
    failure = result.failure
    if failure is None:
        diagnostic = result.diagnostic or GitDiagnostic(
            command=(),
            phase="operation",
            started=bool(result.returncode is not None),
        )
        failure = GitFailure(
            code=result.code or "GIT_COMMAND_FAILED",
            operation=result.kind or "git",
            severity=result.severity if isinstance(result.severity, GitSeverity) else GitSeverity.ERROR,
            diagnostic=diagnostic,
            parameters=result.parameters,
        )
    presentation = _failure_presentation(
        failure,
        translator=translator,
        parameters=None,
        warnings=(),
        partial=False,
    )
    if result.stdout or result.stderr:
        presentation = replace(
            presentation,
            detail=_safe_detail(
                code=presentation.code,
                failure=failure,
                diagnostic=failure.diagnostic,
                parameters=_safe_parameters(failure.parameters),
                stdout_chars=len(result.stdout),
                stderr_chars=len(result.stderr),
            ),
        )
    return presentation


def present_git_observation(
    result: GitObservationResult,
    *,
    translator: Translator | None = None,
) -> GitPresentation:
    """Present a status observation, preserving partial data and warnings."""
    if result.failure is not None:
        primary = _failure_presentation(
            result.failure,
            translator=translator,
            parameters=None,
            warnings=result.warnings,
            partial=result.partial,
        )
        return primary
    warning_items: list[GitPresentation] = []
    for warning in result.warnings:
        warning_items.append(
            _failure_presentation(
                warning,
                translator=translator,
                parameters=None,
                warnings=(),
                partial=False,
            )
        )
    severity = result.severity if isinstance(result.severity, GitSeverity) else (
        GitSeverity.WARNING if warning_items else GitSeverity.INFO
    )
    return GitPresentation(
        code="",
        severity=severity,
        title=_translate(translator, "Git"),
        message="",
        detail=_safe_detail(
            code="",
            diagnostic=result.diagnostic,
        ),
        partial=bool(result.partial),
        warnings=tuple(warning_items),
    )


def present_git_error(
    exc: GitError,
    *,
    translator: Translator | None = None,
) -> GitPresentation:
    """Present a GitError without using its exception text as the identity."""
    diagnostic = exc.diagnostic
    if diagnostic is None:
        diagnostic = GitDiagnostic(
            command=_command_tuple(exc.command),
            returncode=exc.returncode,
            phase="error",
            started=bool(exc.returncode is not None or exc.stdout or exc.stderr),
        )
    failure = GitFailure(
        code=exc.code or "GIT_COMMAND_FAILED",
        operation="error",
        severity=GitSeverity.ERROR,
        diagnostic=diagnostic,
    )
    presentation = _failure_presentation(
        failure,
        translator=translator,
        parameters=None,
        warnings=(),
        partial=False,
    )
    if exc.stdout or exc.stderr:
        presentation = replace(
            presentation,
            detail=_safe_detail(
                code=presentation.code,
                failure=failure,
                diagnostic=diagnostic,
                stdout_chars=len(exc.stdout or ""),
                stderr_chars=len(exc.stderr or ""),
            ),
        )
    return presentation
