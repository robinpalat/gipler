"""Internal domain errors. Application translates them to public errors."""

from __future__ import annotations

class DomainError(Exception):
    """Base class for domain rule violations."""

class InvalidPath(DomainError, ValueError):
    pass

class InvalidWorkspace(DomainError, ValueError):
    pass

class InvalidMembershipRule(DomainError, ValueError):
    pass

class InvalidOperation(DomainError, ValueError):
    pass

class InvalidSnapshot(DomainError, ValueError):
    pass
