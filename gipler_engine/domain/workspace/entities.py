from __future__ import annotations
from dataclasses import dataclass, field
from ..shared.availability import RootAvailability
from ..shared.errors import InvalidWorkspace
from ..shared.ids import ReferenceId, RootId, WorkspaceId
from ..shared.paths import RelativePath
from .values import (
    ReferenceCapability,
    ReferenceStatus,
    ScopeInitializationState,
    SyncDestination,
)

@dataclass(frozen=True, slots=True)
class MasterRoot:
    root_id: RootId
    path: str
    availability: RootAvailability = RootAvailability.AVAILABLE

    def __post_init__(self) -> None:
        if not self.path:
            raise ValueError("master root path must not be empty")

@dataclass(frozen=True, slots=True)
class ReferenceScope:
    state: ScopeInitializationState
    snapshot_id: str = ""
    manifest_digest: str = ""
    root_path: str = ""
    root_device: int = 0
    root_inode: int = 0
    excluded_master_paths: tuple[RelativePath, ...] = ()
    initialized_at: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.state, ScopeInitializationState):
            raise ValueError("invalid scope initialization state")


@dataclass(frozen=True, slots=True)
class Reference:
    reference_id: ReferenceId
    name: str
    analysis_root: str
    sync_destination: SyncDestination | None = None
    capabilities: tuple[ReferenceCapability, ...] = ()
    enabled: bool = True
    status: ReferenceStatus = ReferenceStatus.ACTIVE
    normalization: str = "nfc"
    availability: RootAvailability = RootAvailability.AVAILABLE
    initial_scope: ReferenceScope | None = None

    def __post_init__(self) -> None:
        if not self.reference_id or not self.name or not self.analysis_root:
            raise ValueError("reference id, name and analysis root are required")
        if not self.normalization:
            raise ValueError("reference normalization must not be empty")

    @property
    def is_retired(self) -> bool:
        return self.status is ReferenceStatus.RETIRED

@dataclass(frozen=True, slots=True)
class Workspace:
    workspace_id: WorkspaceId
    name: str
    master: MasterRoot
    references: tuple[Reference, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.workspace_id or not self.name:
            raise ValueError("workspace id and name are required")
        if not self.references:
            raise InvalidWorkspace("workspace must contain at least one reference")
        ids = [ref.reference_id for ref in self.references]
        if len(ids) != len(set(ids)):
            raise InvalidWorkspace("reference ids must be unique")

    def reference(self, reference_id: ReferenceId) -> Reference | None:
        return next((item for item in self.references if item.reference_id == reference_id), None)
