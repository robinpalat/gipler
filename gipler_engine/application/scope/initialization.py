"""Initial scope review proposals built from physical Master and a snapshot."""
from __future__ import annotations

from collections.abc import Iterable

from ...contracts.read_models import (
    ReferenceScopeInitializationView,
    ReferenceSnapshotView,
    ScopeReviewNodeView,
)
from ...domain.analysis.captures import InventoryCapture
from ...domain.inventory.entries import EntryKind
from ...domain.shared.paths import normalize_relative_path


def build_reference_scope_initialization(
    *,
    workspace_id: str,
    reference_id: str,
    master_root: str,
    master_capture: InventoryCapture,
    snapshot: ReferenceSnapshotView,
) -> ReferenceScopeInitializationView:
    """Build Master-only and snapshot-only path reviews.

    The review is purely path/kind based. It never uses snapshot hashes, sizes,
    timestamps or contents. Initial Master exclusions are intended to become
    exact concrete paths, not persistent subtree rules.
    """
    master_entries = {
        entry.relative_path.value: entry.kind
        for entry in master_capture.entries
    }
    snapshot_entries = {
        normalize_relative_path(entry.relative_path): _kind(entry.kind)
        for entry in snapshot.entries
    }
    snapshot_ancestors = _with_ancestors(snapshot_entries)

    master_only_paths = tuple(sorted(
        path for path in master_entries
        if path not in snapshot_entries
    ))
    master_candidates = {
        path for path in master_only_paths
        if path not in snapshot_ancestors
    }

    snapshot_only_paths = tuple(sorted(
        path for path in snapshot_entries
        if path not in master_entries
    ))
    snapshot_candidates: set[str] = set()
    for path in snapshot_only_paths:
        if snapshot_entries[path] is EntryKind.DIRECTORY:
            if any(
                child.startswith(path + "/")
                for child in master_entries
            ):
                continue
        snapshot_candidates.add(path)

    master_nodes = _build_nodes(
        all_paths=master_only_paths,
        candidates=master_candidates,
        checked_by_default=True,
        kinds={path: master_entries[path] for path in master_only_paths},
        details={},
    )
    snapshot_details = {
        path: (
            "Directorio con descendientes presentes en Master; "
            "selecciona rutas individuales para no excluir un subárbol completo."
        )
        for path in snapshot_only_paths
        if snapshot_entries[path] is EntryKind.DIRECTORY
        and path not in snapshot_candidates
    }
    snapshot_nodes = _build_nodes(
        all_paths=snapshot_only_paths,
        candidates=snapshot_candidates,
        checked_by_default=False,
        kinds={path: snapshot_entries[path] for path in snapshot_only_paths},
        details=snapshot_details,
    )
    return ReferenceScopeInitializationView(
        workspace_id=workspace_id,
        reference_id=reference_id,
        snapshot_id=snapshot.snapshot_id,
        snapshot_manifest_digest=snapshot.manifest_digest,
        snapshot_root_path=snapshot.root_path,
        master_root=master_root,
        master_only_nodes=master_nodes,
        snapshot_only_nodes=snapshot_nodes,
        master_only_paths=master_only_paths,
        snapshot_only_paths=snapshot_only_paths,
        master_only_candidate_paths=tuple(sorted(master_candidates)),
        snapshot_only_candidate_paths=tuple(sorted(snapshot_candidates)),
    )


def _kind(value: object) -> EntryKind:
    return EntryKind(str(value).upper())


def _with_ancestors(paths: Iterable[str]) -> set[str]:
    result: set[str] = set()
    for path in paths:
        current = path
        while current:
            result.add(current)
            if "/" not in current:
                break
            current = current.rsplit("/", 1)[0]
    return result


def _build_nodes(
    *,
    all_paths: tuple[str, ...],
    candidates: set[str],
    checked_by_default: bool,
    kinds: dict[str, EntryKind],
    details: dict[str, str],
) -> tuple[ScopeReviewNodeView, ...]:
    included_dirs = {
        path for path in all_paths
        if kinds[path] is EntryKind.DIRECTORY
    }
    for path in all_paths:
        current = _parent(path)
        while current:
            included_dirs.add(current)
            current = _parent(current)
    file_paths = {path for path in all_paths if path not in included_dirs}
    dirs_by_parent: dict[str, list[str]] = {}
    for path in included_dirs:
        dirs_by_parent.setdefault(_parent(path), []).append(path)
    files_by_parent: dict[str, list[str]] = {}
    for path in file_paths:
        files_by_parent.setdefault(_parent(path), []).append(path)

    def build_dir(path: str) -> ScopeReviewNodeView:
        children = tuple(
            build_dir(child) for child in sorted(dirs_by_parent.get(path, ()))
        ) + tuple(
            ScopeReviewNodeView(
                relative_path=child,
                kind=kinds[child].value,
                is_directory=False,
                is_candidate=child in candidates,
                checked_by_default=checked_by_default and child in candidates,
                detail=details.get(child, ""),
            )
            for child in sorted(files_by_parent.get(path, ()))
        )
        return ScopeReviewNodeView(
            relative_path=path,
            kind=EntryKind.DIRECTORY.value,
            is_directory=True,
            is_candidate=path in candidates,
            checked_by_default=checked_by_default and path in candidates,
            children=children,
            detail=details.get(path, ""),
        )

    top_dirs = sorted(
        path for path in included_dirs
        if _parent(path) not in included_dirs
    )
    top_files = tuple(
        ScopeReviewNodeView(
            relative_path=path,
            kind=kinds[path].value,
            is_directory=False,
            is_candidate=path in candidates,
            checked_by_default=checked_by_default and path in candidates,
            detail=details.get(path, ""),
        )
        for path in sorted(files_by_parent.get("", ()))
    )
    return tuple(build_dir(path) for path in top_dirs) + top_files


def _parent(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""
