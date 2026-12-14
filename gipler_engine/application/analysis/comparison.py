from __future__ import annotations

from collections.abc import Iterable

from ...domain.comparison.policy import compare_inventories
from ...domain.comparison.results import ComparisonResult
from ...domain.inventory.entries import InventoryEntry
from ...domain.membership.evaluator import covers_path
from ...domain.shared.paths import RelativePath
from .membership import EffectiveInventory


def suppress_indeterminate_results(
    results: Iterable[ComparisonResult],
    indeterminate_paths: Iterable[RelativePath],
) -> tuple[ComparisonResult, ...]:
    """Remove comparison results covered by I_R from the current Master scope."""
    paths = tuple(indeterminate_paths)
    if not paths:
        return tuple(results)
    return tuple(
        result for result in results
        if not any(
            covers_path(path.value, result.relative_path.value)
            for path in paths
        )
    )


def suppress_excluded_results(
    results: Iterable[ComparisonResult],
    excluded_paths: Iterable[RelativePath],
) -> tuple[ComparisonResult, ...]:
    """Remove comparison results covered by a reference exclusion (E_R).

    E_R remains exclusive to the reference inventory; this only stops the
    surviving Master entry from being presented as a residual ONLY_MASTER
    difference. Unrelated paths are unaffected.
    """
    paths = tuple(excluded_paths)
    if not paths:
        return tuple(results)
    return tuple(
        result for result in results
        if not any(
            covers_path(path.value, result.relative_path.value)
            for path in paths
        )
    )


class ComparisonService:
    """Compares effective inventories produced by Membership."""

    def compare(self, master_entries: object,
                reference_entries: Iterable[InventoryEntry] | None = None) -> tuple[ComparisonResult, ...]:
        if isinstance(master_entries, EffectiveInventory):
            if reference_entries is not None:
                raise ValueError("reference entries must not be supplied with EffectiveInventory")
            return self.compare_effective(master_entries)
        if reference_entries is None:
            raise TypeError("reference entries are required")
        return compare_inventories(master_entries, reference_entries)  # type: ignore[arg-type]

    def compare_effective(self, effective: EffectiveInventory) -> tuple[ComparisonResult, ...]:
        results = compare_inventories(
            effective.master_entries,
            effective.reference_entries,
        )
        # An I_M-covered master path is outside this reference's comparison
        # scope. If a stale/reference-side capture still contains that path, it
        # must not appear as an artificial MISSING. E_R applies only to the
        # reference inventory, so its surviving Master entries are suppressed
        # here instead of being shown as residual ONLY_MASTER differences.
        return suppress_excluded_results(
            suppress_indeterminate_results(
                results, effective.indeterminate_paths
            ),
            effective.excluded_paths,
        )
