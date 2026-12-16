"""Identity application layer.

Provides the composition subsystem wired by ``build_engine``. Phase I-1
attaches the persistence port and implements contracts C-02 (namespace
activation) and C-03 (identity lookup). Imports are restricted to contracts
(and this package only).
"""
from __future__ import annotations

from ..contracts.errors import NotFound, Unavailable
from ..contracts.ports.identity import (
    FileIdentityDTO,
    IdentityStore,
    IdentityStoreInfoDTO,
    NamespaceActivationDTO,
)


class IdentitySubsystem:
    """Composition root for Identity.

    Holds the persistence port when wired by the composition root and
    exposes the C-02/C-03 contracts. Close is idempotent and flips the
    active flag so lifecycle smoke tests can observe a clean shutdown path.
    """

    def __init__(self, store: IdentityStore | None = None) -> None:
        self._active = True
        self._store = store

    @property
    def active(self) -> bool:
        return self._active

    @property
    def has_store(self) -> bool:
        return self._store is not None

    @property
    def store_info(self) -> IdentityStoreInfoDTO:
        if self._store is None:
            return IdentityStoreInfoDTO()
        return self._store.store_info()

    def activate_namespace(self, workspace_id: str) -> NamespaceActivationDTO:
        """Contract C-02: initialize/activate the workspace namespace."""
        return self._require_store().activate_namespace(workspace_id)

    def get_identity(self, identity_id: str) -> FileIdentityDTO:
        """Contract C-03: read a file identity; rejects when not found."""
        found = self._require_store().get_identity(identity_id)
        if found is None:
            raise NotFound(f"identity not found: {identity_id}")
        return found

    def close(self) -> None:
        if self._store is not None:
            self._store.close()
        self._active = False

    def _require_store(self) -> IdentityStore:
        if self._store is None or not self._active:
            raise Unavailable("identity store is not available")
        return self._store
