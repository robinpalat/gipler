from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class IdentityStoreInfoDTO:
    """Store info for the Identity subsystem.

    ``store_instance_id`` identifies the physical store instance (T-03);
    ``available`` reports whether a store is attached.
    """

    store_instance_id: str = ""
    available: bool = False


@dataclass(frozen=True, slots=True)
class NamespaceActivationDTO:
    """Result of activating the workspace namespace (contract C-02)."""

    namespace_id: str
    workspace_id: str
    store_instance_id: str
    state: str
    schema_version: int


@dataclass(frozen=True, slots=True)
class FileIdentityDTO:
    """Stored file identity record (contract C-03)."""

    identity_id: str
    namespace_id: str
    origin: str
    technical_state: str
    revision: int
    created_at: str
    updated_at: str


class IdentityStore(Protocol):
    """Persistence port for the Identity subsystem.

    Phase I-1 implements the C-02/C-03 operations against the dedicated
    Identity store.
    """

    def activate_namespace(self, workspace_id: str) -> NamespaceActivationDTO: ...

    def get_identity(self, identity_id: str) -> FileIdentityDTO | None: ...

    def store_info(self) -> IdentityStoreInfoDTO: ...

    def close(self) -> None: ...
