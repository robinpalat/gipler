"""Durable resource authority subsystem (B2).

Public surface: identity resolution, canonical OS lock manager, Authority DB
store and the acquisition/fencing service used to gate physical effects.
"""
from .identity import (
    CERTAIN,
    DEGRADED,
    FILE,
    LOGICAL,
    POSIX,
    SUBTREE,
    UNKNOWN,
    WINDOWS_LOCAL,
    WORKSPACE,
    IdentityError,
    ResourceIdentity,
    anchor_key,
    contained_in_subtree,
    normalize_name,
    object_key,
    resolve_target,
    resolve_workspace,
)
from .config import (
    AuthorityConfig,
    AuthorityConfigError,
    read_authority_config,
    resolve_authority_config,
    write_authority_config,
)
from .diagnostics import (
    AuthorityStatus,
    OwnerStatus,
    PendingAcquisition,
    PendingLease,
    inspect_authority,
)
from .lock import (
    EXCLUSIVE,
    SHARED,
    AuthorityLockManager,
    LockSet,
    LockSpec,
)
from .service import (
    Acquisition,
    AcquisitionGuard,
    AuthorityService,
    PlanAuthorityGuard,
    ScopeRequest,
    TreeAuthorityGuard,
    scopes_for_plan,
    scopes_for_tree,
)
from .store import SCHEMA_VERSION, AuthorityStore

__all__ = [
    "CERTAIN", "DEGRADED", "FILE", "LOGICAL", "POSIX", "SUBTREE", "UNKNOWN",
    "WINDOWS_LOCAL", "WORKSPACE", "IdentityError", "ResourceIdentity",
    "anchor_key", "contained_in_subtree", "normalize_name", "object_key", "resolve_target",
    "resolve_workspace", "EXCLUSIVE", "SHARED", "AuthorityLockManager",
    "LockSet", "LockSpec", "AuthorityService", "Acquisition",
    "AcquisitionGuard", "PlanAuthorityGuard", "TreeAuthorityGuard",
    "ScopeRequest", "scopes_for_plan", "scopes_for_tree",
    "SCHEMA_VERSION", "AuthorityStore",
]
