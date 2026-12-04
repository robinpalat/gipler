"""Read-only proposals for Master structural directories excluded by rules."""
from __future__ import annotations

from ...contracts.read_models import StructuralDirectoryProposalView
from ...domain.inventory.entries import EntryKind
from ...domain.membership.evaluator import covers_path
from .membership import EffectiveInventory


def structural_directory_proposals(
    effective: EffectiveInventory,
) -> tuple[StructuralDirectoryProposalView, ...]:
    """Find non-empty Master directories with no effective descendants.

    Eligibility is based on the effective inventory and the existing I_R/E_R
    rules. A directory is not proposed when it has a Reference counterpart,
    physically empty content, or any effective Master descendant.
    """
    master_raw = tuple(effective.master_capture.entries)
    master_effective = tuple(effective.master_entries)
    reference_effective = tuple(effective.reference_entries)
    indeterminate = tuple(effective.indeterminate_paths)
    excluded = tuple(effective.excluded_paths)
    effective_paths = {
        entry.relative_path.value for entry in master_effective
    }
    reference_paths = {
        entry.relative_path.value for entry in reference_effective
    }
    proposals: list[StructuralDirectoryProposalView] = []
    for directory in master_raw:
        if directory.kind is not EntryKind.DIRECTORY:
            continue
        path = directory.relative_path.value
        if path not in effective_paths:
            continue
        if any(
            ref_path == path or ref_path.startswith(path + "/")
            for ref_path in reference_paths
        ):
            continue
        physical_files = tuple(
            entry for entry in master_raw
            if entry.kind is EntryKind.FILE
            and entry.relative_path.value.startswith(path + "/")
        )
        if not physical_files:
            continue
        if any(
            entry_path.startswith(path + "/")
            for entry_path in effective_paths
        ):
            continue
        all_rules = (*indeterminate, *excluded)
        if any(
            not any(
                covers_path(rule.value, entry.relative_path.value)
                for rule in all_rules
            )
            for entry in physical_files
        ):
            continue
        indeterminate_files = sum(
            1 for entry in physical_files
            if any(
                covers_path(rule.value, entry.relative_path.value)
                for rule in indeterminate
            )
        )
        excluded_files = sum(
            1 for entry in physical_files
            if any(
                covers_path(rule.value, entry.relative_path.value)
                for rule in excluded
            )
        )
        applicability = tuple(
            rule.value for rule in (*indeterminate, *excluded)
            if covers_path(rule.value, path)
            or any(
                covers_path(rule.value, entry.relative_path.value)
                for entry in physical_files
            )
        )
        proposals.append(StructuralDirectoryProposalView(
            relative_path=path,
            physical_file_count=len(physical_files),
            effective_file_count=0,
            indeterminate_file_count=indeterminate_files,
            excluded_file_count=excluded_files,
            membership_rule_paths=tuple(dict.fromkeys(applicability)),
        ))
    return tuple(sorted(proposals, key=lambda item: item.relative_path))
