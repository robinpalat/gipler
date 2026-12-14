"""Hierarchical snapshot exclusion proposals.

The proposal is read-only. It reuses the canonical Membership evaluator with
hypothetical rules and never persists them.
"""
from __future__ import annotations

from collections.abc import Iterable

from ...contracts.read_models import (
    EntryView,
    ReferenceSnapshotView,
    SnapshotExclusionNodeView,
    SnapshotExclusionProposalView,
)
from ...domain.inventory.entries import EntryKind
from ...domain.membership.evaluator import covers_path
from ...domain.shared.paths import normalize_relative_path
from ..analysis.membership import EffectiveInventory, MembershipService, RuleLike


def build_snapshot_exclusion_proposal(
    effective: EffectiveInventory,
    snapshot: ReferenceSnapshotView,
    entries: Iterable[EntryView],
    membership: MembershipService,
    rules: Iterable[RuleLike] | None = None,
) -> SnapshotExclusionProposalView:
    """Build a reviewable file/directory exclusion proposal.

    Candidate files keep the A.9.3 semantics. Candidate directories are found
    bottom-up after simulating the exclusion of every candidate file. A
    candidate directory is shown only when it has physical file descendants,
    no snapshot representation, and no remaining effective descendants other
    than directories that are themselves candidates.
    """
    reference_id = str(effective.reference_id)
    snapshot_paths = {
        normalize_relative_path(entry.relative_path)
        for entry in snapshot.entries
    }
    snapshot_ancestors = _path_and_ancestors(snapshot_paths)

    master_raw = tuple(effective.master_capture.entries)
    current_effective_paths = {
        entry.relative_path.value for entry in effective.master_entries
    }
    current_effective_files = {
        entry.relative_path.value
        for entry in effective.master_entries
        if entry.kind is EntryKind.FILE
    }
    physical_files = tuple(
        entry for entry in master_raw if entry.kind is EntryKind.FILE
    )
    raw_directories = {
        entry.relative_path.value
        for entry in master_raw
        if entry.kind is EntryKind.DIRECTORY
        and entry.relative_path.value not in snapshot_ancestors
    }

    candidate_files = _candidate_files(
        entries,
        snapshot_paths,
        current_effective_files,
    )

    current_rules = tuple(
        rules if rules is not None else membership.rules_for(reference_id)
    )
    proposed_rules = (
        *current_rules,
        *(("MASTER", path) for path in candidate_files),
    )
    simulated = membership.effective_inventory(
        reference_id,
        effective.master_capture,
        effective.reference_capture,
        rules=proposed_rules,
    )
    simulated_paths = {
        entry.relative_path.value for entry in simulated.master_entries
    }

    candidate_directories = _candidate_directories(
        raw_directories=raw_directories,
        physical_files=physical_files,
        current_effective_paths=current_effective_paths,
        simulated_paths=simulated_paths,
        snapshot_ancestors=snapshot_ancestors,
    )

    included_directories = _included_directories(
        candidate_files, candidate_directories
    )
    nodes = _build_nodes(
        included_directories=included_directories,
        candidate_files=candidate_files,
        candidate_directories=candidate_directories,
        physical_files=physical_files,
        current_effective_files=current_effective_files,
        effective=effective,
    )
    return SnapshotExclusionProposalView(
        workspace_id=str(effective.workspace_id),
        reference_id=reference_id,
        snapshot_id=snapshot.snapshot_id,
        snapshot_root_path=snapshot.root_path,
        snapshot_manifest_digest=snapshot.manifest_digest,
        rules_revision_id=effective.rules_revision_id,
        nodes=nodes,
        file_candidates=candidate_files,
        directory_candidates=tuple(sorted(candidate_directories)),
        physical_file_count=len(physical_files),
        effective_file_count=len(current_effective_files),
    )


def _candidate_files(
    entries: Iterable[EntryView],
    snapshot_paths: set[str],
    effective_files: set[str],
) -> tuple[str, ...]:
    candidates: set[str] = set()
    for entry in entries:
        if not getattr(entry, "present_in_master", False):
            continue
        if str(getattr(entry, "comparison", "")) != "ONLY_MASTER":
            continue
        kind = (
            str(getattr(entry, "left_kind", "") or "")
            or str(getattr(entry, "kind", "") or "")
        )
        if kind != EntryKind.FILE.value:
            continue
        path = normalize_relative_path(str(entry.relative_path))
        if path in snapshot_paths or path not in effective_files:
            continue
        candidates.add(path)
    return tuple(sorted(candidates))


def _candidate_directories(
    *,
    raw_directories: set[str],
    physical_files: tuple,
    current_effective_paths: set[str],
    simulated_paths: set[str],
    snapshot_ancestors: set[str],
) -> set[str]:
    candidates: set[str] = set()
    ordered = sorted(
        raw_directories,
        key=lambda path: (path.count("/"), path),
        reverse=True,
    )
    for path in ordered:
        if path not in current_effective_paths:
            continue
        if path in snapshot_ancestors:
            continue
        if not any(
            entry.relative_path.value.startswith(path + "/")
            for entry in physical_files
        ):
            continue
        remaining = (
            entry_path
            for entry_path in simulated_paths
            if entry_path.startswith(path + "/")
            and not _covered_by_directory(entry_path, candidates)
        )
        if any(remaining):
            continue
        candidates.add(path)
    return candidates


def _covered_by_directory(path: str, directories: set[str]) -> bool:
    return any(
        path == directory or path.startswith(directory + "/")
        for directory in directories
    )


def _path_and_ancestors(paths: Iterable[str]) -> set[str]:
    result: set[str] = set()
    for path in paths:
        current = path
        while current:
            result.add(current)
            if "/" not in current:
                break
            current = current.rsplit("/", 1)[0]
    return result


def _included_directories(
    candidate_files: tuple[str, ...],
    candidate_directories: set[str],
) -> set[str]:
    included = set(candidate_directories)
    for path in (*candidate_files, *candidate_directories):
        current = _parent(path)
        while current:
            included.add(current)
            current = _parent(current)
    return included


def _build_nodes(
    *,
    included_directories: set[str],
    candidate_files: tuple[str, ...],
    candidate_directories: set[str],
    physical_files: tuple,
    current_effective_files: set[str],
    effective: EffectiveInventory,
) -> tuple[SnapshotExclusionNodeView, ...]:
    dirs_by_parent: dict[str, list[str]] = {}
    for directory in included_directories:
        dirs_by_parent.setdefault(_parent(directory), []).append(directory)
    files_by_parent: dict[str, list[str]] = {}
    for path in candidate_files:
        files_by_parent.setdefault(_parent(path), []).append(path)

    def build_directory(path: str) -> SnapshotExclusionNodeView:
        physical = tuple(
            entry for entry in physical_files
            if entry.relative_path.value.startswith(path + "/")
        )
        effective_files = tuple(
            candidate for candidate in current_effective_files
            if candidate.startswith(path + "/")
        )
        candidate_files_below = tuple(
            candidate for candidate in candidate_files
            if candidate.startswith(path + "/")
        )
        indeterminate = tuple(
            rule.value for rule in effective.indeterminate_paths
            if covers_path(rule.value, path)
            or any(
                covers_path(rule.value, entry.relative_path.value)
                for entry in physical
            )
        )
        excluded = tuple(
            rule.value for rule in effective.excluded_paths
            if covers_path(rule.value, path)
            or any(
                covers_path(rule.value, entry.relative_path.value)
                for entry in physical
            )
        )
        indeterminate_files = sum(
            1 for entry in physical
            if any(
                covers_path(rule_path, entry.relative_path.value)
                for rule_path in indeterminate
            )
        )
        excluded_files = sum(
            1 for entry in physical
            if any(
                covers_path(rule_path, entry.relative_path.value)
                for rule_path in excluded
            )
        )
        children = tuple(
            build_directory(child)
            for child in sorted(dirs_by_parent.get(path, ()))
        ) + tuple(
            SnapshotExclusionNodeView(
                relative_path=child,
                is_directory=False,
                is_candidate=True,
            )
            for child in sorted(files_by_parent.get(path, ()))
        )
        return SnapshotExclusionNodeView(
            relative_path=path,
            is_directory=True,
            is_candidate=path in candidate_directories,
            physical_file_count=len(physical),
            effective_file_count=len(effective_files),
            candidate_file_count=len(candidate_files_below),
            indeterminate_file_count=indeterminate_files,
            excluded_file_count=excluded_files,
            dependency_file_paths=candidate_files_below,
            membership_rule_paths=tuple(
                dict.fromkeys((*indeterminate, *excluded))
            ),
            children=children,
        )

    top_level_dirs = sorted(
        directory for directory in included_directories
        if _parent(directory) not in included_directories
    )
    top_level_files = tuple(
        SnapshotExclusionNodeView(
            relative_path=path,
            is_directory=False,
            is_candidate=True,
        )
        for path in sorted(files_by_parent.get("", ()))
        if _parent(path) not in included_directories
    )
    return tuple(build_directory(path) for path in top_level_dirs) + top_level_files


def _parent(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""
