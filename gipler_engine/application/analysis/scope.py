"""Derived comparison scope, separate from Membership evaluation."""
from __future__ import annotations

import os
from dataclasses import dataclass

from ...contracts.results import ScopeState
from ...domain.analysis.captures import InventoryCapture
from ...domain.inventory.entries import InventoryEntry
from ...domain.psr import ReferenceSnapshot
from ...domain.shared.paths import normalize_relative_path
from ...domain.workspace.entities import ReferenceScope
from ...domain.workspace.values import ScopeInitializationState
from .membership import EffectiveInventory


@dataclass(frozen=True, slots=True)
class ScopeProjection:
    """Effective inventories restricted by the persisted initial scope."""

    state: ScopeState
    master_entries: tuple[InventoryEntry, ...]
    reference_entries: tuple[InventoryEntry, ...]
    initial_excluded_paths: tuple[str, ...] = ()
    out_of_scope_master_paths: tuple[str, ...] = ()
    review_reasons: tuple[str, ...] = ()
    snapshot_id: str = ""


def project_reference_scope(
    effective: EffectiveInventory,
    scope: ReferenceScope | None,
    snapshot: ReferenceSnapshot | None,
    reference_capture: InventoryCapture,
) -> ScopeProjection:
    """Apply persisted initial Master exclusions as exact paths.

    Membership remains the authority for I_R/E_R because ``effective`` is
    already filtered by it. This function only removes the exact Master paths
    reviewed during initialization. It never applies a prefix/subtree rule.
    """
    if scope is None:
        return ScopeProjection(
            state=ScopeState.LEGACY,
            master_entries=effective.master_entries,
            reference_entries=effective.reference_entries,
        )

    if scope.state is ScopeInitializationState.PENDING:
        return ScopeProjection(
            state=ScopeState.PENDING,
            master_entries=effective.master_entries,
            reference_entries=effective.reference_entries,
            review_reasons=("SCOPE_INITIALIZATION_PENDING",),
        )

    excluded = tuple(
        sorted(normalize_relative_path(path.value) for path in scope.excluded_master_paths)
    )
    excluded_set = set(excluded)
    master_entries = tuple(
        entry for entry in effective.master_entries
        if entry.relative_path.value not in excluded_set
    )
    out_of_scope = tuple(sorted(
        entry.relative_path.value
        for entry in effective.master_entries
        if entry.relative_path.value in excluded_set
    ))

    reasons: list[str] = []
    if snapshot is None:
        reasons.append("SNAPSHOT_UNAVAILABLE")
    else:
        if scope.snapshot_id != str(snapshot.identity.snapshot_id):
            reasons.append("SCOPE_SNAPSHOT_CHANGED")
        if scope.manifest_digest and scope.manifest_digest != snapshot.manifest_digest:
            reasons.append("SCOPE_SNAPSHOT_DIGEST_CHANGED")
        if not _root_identity_matches(scope, reference_capture):
            reasons.append("SCOPE_REFERENCE_ROOT_CHANGED")
        if not _reference_structure_matches(snapshot, reference_capture):
            reasons.append("SCOPE_REFERENCE_STRUCTURE_CHANGED")

    state = ScopeState.REVIEW_REQUIRED if reasons else ScopeState.COMPLETE
    return ScopeProjection(
        state=state,
        master_entries=master_entries,
        reference_entries=effective.reference_entries,
        initial_excluded_paths=excluded,
        out_of_scope_master_paths=out_of_scope,
        review_reasons=tuple(reasons),
        snapshot_id=scope.snapshot_id,
    )


def _root_identity_matches(
    scope: ReferenceScope, reference_capture: InventoryCapture
) -> bool:
    result = reference_capture.result
    if not result.root_path:
        return False
    if _path(scope.root_path) != _path(result.root_path):
        return False
    if scope.root_device and int(scope.root_device) != int(result.root_device):
        return False
    if scope.root_inode and int(scope.root_inode) != int(result.root_inode):
        return False
    return True


def _reference_structure_matches(
    snapshot: ReferenceSnapshot, reference_capture: InventoryCapture
) -> bool:
    snapshot_entries = {
        entry.relative_path.value: entry.kind
        for entry in snapshot.entries
    }
    current_entries = {
        entry.relative_path.value: entry.kind
        for entry in reference_capture.entries
    }
    return snapshot_entries == current_entries


def _path(value: object) -> str:
    return os.path.normpath(str(value or ""))
