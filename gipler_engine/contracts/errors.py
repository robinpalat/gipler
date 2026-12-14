"""Typed public errors. They are part of the public API, not domain internals."""

from __future__ import annotations


class EngineError(Exception):
    """Base class for expected public engine failures."""

    code = "ENGINE_ERROR"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


class ValidationError(EngineError):
    """The request or resulting configuration is invalid."""

    code = "VALIDATION_ERROR"


class NotFound(EngineError):
    """A requested workspace, reference, analysis, plan or operation is absent."""

    code = "NOT_FOUND"


class Conflict(EngineError):
    """A version, identity or scope conflict prevents the command."""

    code = "CONFLICT"


class StaleRevision(Conflict):
    """The expected configuration revision is no longer current."""

    code = "STALE_REVISION"


class Unavailable(EngineError):
    """A required root or service is not available."""

    code = "UNAVAILABLE"


class Unauthorized(EngineError):
    """The command lacks explicit authorization."""

    code = "UNAUTHORIZED"


class OperationCancelled(EngineError):
    """A cooperative operation was cancelled before its commit point."""

    code = "OPERATION_CANCELLED"


class Blocked(EngineError):
    """The requested operation is blocked by a domain or safety condition."""

    code = "BLOCKED"


class ExternalFailure(EngineError):
    """A technical dependency failed unexpectedly."""

    code = "EXTERNAL_FAILURE"


class ConfigurationCorrupted(EngineError):
    """A persisted document is unreadable or structurally invalid."""

    code = "CONFIGURATION_CORRUPTED"
