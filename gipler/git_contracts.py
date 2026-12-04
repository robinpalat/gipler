"""Stable Git diagnostic, failure and observation contracts.

The module is intentionally independent from Qt and from Git execution. It
contains data only, so presentation and Git integration can evolve separately.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Generic, Mapping, TypeVar
from urllib.parse import urlsplit, urlunsplit


class GitSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


_SENSITIVE_FLAGS = frozenset(
    {
        "--password",
        "--passphrase",
        "--token",
        "--access-token",
        "--credential",
        "--credentials",
        "--secret",
        "--api-key",
        "-m",
        "--message",
    }
)
_SENSITIVE_KEY_PARTS = (
    "password",
    "passphrase",
    "token",
    "secret",
    "credential",
    "api_key",
    "apikey",
    "private_key",
)


def _redact_url(value: str) -> str:
    if "://" not in value or "@" not in value:
        return value
    try:
        parsed = urlsplit(value)
    except ValueError:
        return value
    if not parsed.scheme or not parsed.netloc or "@" not in parsed.netloc:
        return value
    host = parsed.hostname or ""
    if parsed.port is not None:
        host = f"{host}:{parsed.port}"
    netloc = f"<redacted>@{host}" if host else "<redacted>"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def _redact_command(command: tuple[str, ...] | list[str] | None) -> tuple[str, ...]:
    result: list[str] = []
    redact_next = False
    for raw in command or ():
        value = str(raw)
        if redact_next:
            result.append("<redacted>")
            redact_next = False
            continue
        flag = value.split("=", 1)[0].lower()
        if flag in _SENSITIVE_FLAGS:
            if "=" in value:
                result.append(f"{flag}=<redacted>")
            else:
                result.append(value)
                redact_next = True
            continue
        result.append(_redact_url(value))
    return tuple(result)


def _is_sensitive_key(key: object) -> bool:
    lowered = str(key).lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _safe_value(value):
    if isinstance(value, Mapping):
        return {
            _redact_url(str(key)) if not _is_sensitive_key(key) else str(key): "<redacted>"
            if _is_sensitive_key(key)
            else _safe_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return tuple(_safe_value(item) for item in value)
    if isinstance(value, str):
        return _redact_url(value)
    return value


def _safe_parameters(parameters: Mapping[str, object] | None) -> dict[str, object]:
    if not parameters:
        return {}
    return {
        str(key): "<redacted>" if _is_sensitive_key(key) else _safe_value(value)
        for key, value in parameters.items()
    }


def _safe_repr_parameters(parameters: Mapping[str, object] | None) -> str:
    return repr(sorted(str(key) for key in (parameters or {})))


@dataclass(frozen=True, slots=True)
class GitDiagnostic:
    """Technical evidence from one Git attempt, without user-facing text."""

    command: tuple[str, ...] = ()
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    phase: str = ""
    parameters: Mapping[str, object] = field(default_factory=dict)
    started: bool = True
    timed_out: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "command", _redact_command(self.command))
        object.__setattr__(self, "parameters", _safe_parameters(self.parameters))

    def __repr__(self) -> str:
        return (
            "GitDiagnostic("
            f"command=<{len(self.command)} args>, "
            f"phase={self.phase!r}, returncode={self.returncode!r}, "
            f"started={self.started!r}, timed_out={self.timed_out!r}, "
            f"stdout=<{len(self.stdout)} chars>, "
            f"stderr=<{len(self.stderr)} chars>, "
            f"parameters={_safe_repr_parameters(self.parameters)})"
        )


@dataclass(frozen=True, slots=True)
class GitFailure:
    """Semantic condition identified by Gipler, independent from presentation."""

    code: str
    operation: str = ""
    severity: GitSeverity = GitSeverity.ERROR
    diagnostic: GitDiagnostic | None = None
    retryable: bool | None = None
    parameters: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.severity, GitSeverity):
            object.__setattr__(self, "severity", GitSeverity(self.severity))
        object.__setattr__(self, "parameters", _safe_parameters(self.parameters))

    def __repr__(self) -> str:
        return (
            "GitFailure("
            f"code={self.code!r}, operation={self.operation!r}, "
            f"severity={self.severity.value!r}, retryable={self.retryable!r}, "
            f"diagnostic={'<redacted>' if self.diagnostic is not None else 'None'}, "
            f"parameters={_safe_repr_parameters(self.parameters)})"
        )


@dataclass(frozen=True, slots=True)
class GitObservationResult:
    """Result of the status observer, separate from a Git operation result."""

    repository: str = ""
    status: object | None = None
    files: tuple[object, ...] = ()
    failure: GitFailure | None = None
    diagnostic: GitDiagnostic | None = None
    severity: GitSeverity | None = None
    complete: bool = True
    warnings: tuple[GitFailure, ...] = ()

    @property
    def ok(self) -> bool:
        return self.complete and self.failure is None and self.status is not None

    @property
    def has_status(self) -> bool:
        return self.status is not None

    @property
    def has_data(self) -> bool:
        return self.status is not None or bool(self.files)

    @property
    def partial(self) -> bool:
        return not self.complete and self.has_data

    def __repr__(self) -> str:
        return (
            "GitObservationResult("
            f"repository={self.repository!r}, "
            f"has_status={self.has_status!r}, files={len(self.files)}, "
            f"failure={'<redacted>' if self.failure is not None else 'None'}, "
            f"diagnostic={'<redacted>' if self.diagnostic is not None else 'None'}, "
            f"severity={self.severity.value if isinstance(self.severity, GitSeverity) else self.severity!r}, "
            f"complete={self.complete!r}, warnings={len(self.warnings)})"
        )

_QueryValue = TypeVar("_QueryValue")


@dataclass(frozen=True, slots=True)
class GitQueryResult(Generic[_QueryValue]):
    """Immutable result of one internal, read-only Git query.

    ``value=None`` means that no usable payload was obtained.  A valid empty
    result is represented by an empty value (for example ``frozenset()``) with
    ``complete=True`` and ``failure=None``.
    """

    value: _QueryValue | None
    diagnostic: GitDiagnostic
    complete: bool = True
    failure: GitFailure | None = None
    warnings: tuple[GitFailure, ...] = ()

    @property
    def ok(self) -> bool:
        return self.failure is None and self.complete

    @property
    def partial(self) -> bool:
        return not self.complete and self.value is not None

    @property
    def empty(self) -> bool:
        if not self.ok:
            return False
        value = self.value
        if isinstance(value, (str, bytes, tuple, list, set, frozenset, dict)):
            return len(value) == 0
        return False

    def __repr__(self) -> str:
        return (
            "GitQueryResult("
            f"has_value={self.value is not None}, "
            f"complete={self.complete!r}, "
            f"failure={'<redacted>' if self.failure is not None else 'None'}, "
            f"diagnostic={'<redacted>' if self.diagnostic is not None else 'None'}, "
            f"warnings={len(self.warnings)})"
        )
