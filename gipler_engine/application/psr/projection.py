"""Pure projections from accepted PSR snapshots to comparison inputs."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from ...domain.inventory.entries import InventoryEntry, ObservationState
from ...domain.inventory.values import EntryMetadata
from ...domain.membership.evaluator import covers_path
from ...domain.psr import ReferenceSnapshot, SnapshotEntry
from ...domain.shared.ids import RootId
from ...domain.shared.paths import RelativePath
from ..analysis.membership import EffectiveInventory


@dataclass(frozen=True, slots=True)
class PsrProjectedInputs:
    """Snapshot and current inventories ready for future historical comparisons."""

    snapshot_entries: tuple[InventoryEntry, ...]
    reference_entries: tuple[InventoryEntry, ...]
    master_entries: tuple[InventoryEntry, ...]
    master_indeterminate_paths: tuple[RelativePath, ...] = ()


def snapshot_entry_to_inventory_entry(
    entry: SnapshotEntry,
    *,
    root_id: RootId,
) -> InventoryEntry:
    """Map one immutable snapshot entry without filesystem access."""
    return InventoryEntry(
        root_id=root_id,
        relative_path=entry.relative_path,
        kind=entry.kind,
        exists=True,
        metadata=EntryMetadata(
            size=entry.size,
            mode=entry.mode,
            mtime=0.0,
            link_target=entry.link_target,
        ),
        fingerprint=entry.content_hash,
        link_target=entry.link_target,
        observation=ObservationState.STABLE,
    )


def project_snapshot_entries(
    snapshot: ReferenceSnapshot,
    excluded_paths: Iterable[RelativePath] = (),
) -> tuple[InventoryEntry, ...]:
    """Convert and project snapshot entries with E_R only.

    The snapshot is never mutated. I_R is intentionally not applied.
    """
    root_id = RootId(str(snapshot.identity.snapshot_id))
    entries = tuple(
        snapshot_entry_to_inventory_entry(entry, root_id=root_id)
        for entry in snapshot.entries
    )
    exclusions = tuple(excluded_paths)
    if not exclusions:
        return entries
    return tuple(
        entry for entry in entries
        if not any(
            covers_path(path.value, entry.relative_path.value)
            for path in exclusions
        )
    )


def project_comparison_inputs(
    snapshot: ReferenceSnapshot,
    effective: EffectiveInventory,
) -> PsrProjectedInputs:
    """Prepare snapshot/current entries without re-filtering current inventories."""
    if (
        str(snapshot.identity.workspace_id) != str(effective.workspace_id)
        or str(snapshot.identity.reference_id) != str(effective.reference_id)
    ):
        raise ValueError(
            "snapshot and EffectiveInventory belong to different "
            "workspace/reference identities"
        )
    return PsrProjectedInputs(
        snapshot_entries=project_snapshot_entries(
            snapshot, effective.excluded_paths
        ),
        reference_entries=effective.reference_entries,
        master_entries=effective.master_entries,
        master_indeterminate_paths=effective.indeterminate_paths,
    )
