"""Read-only proposal of Master files absent from an accepted Reference snapshot."""
from __future__ import annotations

from collections.abc import Iterable

from ...contracts.read_models import EntryView, ReferenceSnapshotView
from ...domain.shared.paths import normalize_relative_path


def absent_master_files(
    snapshot: ReferenceSnapshotView,
    master_entries: Iterable[EntryView],
) -> tuple[str, ...]:
    """Return effective Master files whose normalized path is not in snapshot.

    Only effective Master-only files are candidates. The comparison must
    classify the path as ONLY_MASTER; files already present in the current
    effective Reference are outside this proposal even if an older accepted
    snapshot lacks them. Snapshot path existence is the only PSR criterion.
    Hashes, sizes, timestamps and content differences are ignored.
    """
    snapshot_paths = {
        normalize_relative_path(entry.relative_path)
        for entry in snapshot.entries
    }
    candidates: set[str] = set()
    for entry in master_entries:
        if not getattr(entry, "present_in_master", False):
            continue
        if str(getattr(entry, "comparison", "")) != "ONLY_MASTER":
            continue
        kind = (
            str(getattr(entry, "left_kind", "") or "")
            or str(getattr(entry, "kind", "") or "")
        )
        if kind != "FILE":
            continue
        path = normalize_relative_path(str(entry.relative_path))
        if path not in snapshot_paths:
            candidates.add(path)
    return tuple(sorted(candidates))
