"""Identity subsystem.

Public surface: the ``IdentitySubsystem`` composition root. Phase I-1
attaches the persistence port for contracts C-02/C-03; domain entities
arrive in later phases.
"""
from __future__ import annotations

from .application import IdentitySubsystem

__all__ = ["IdentitySubsystem"]
