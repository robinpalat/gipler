from __future__ import annotations

from collections.abc import Iterable
from ..inventory.entries import EntryKind, InventoryEntry, ObservationState
from ..shared.paths import RelativePath
from .results import (
    AuxiliaryDifference,
    ComparisonEvidence,
    ComparisonOutcome,
    ComparisonResult,
)

_NOT_COMPARABLE_OBSERVATIONS = {
    ObservationState.ERROR,
    ObservationState.UNSTABLE,
}


def _evidence(codes: tuple[str, ...], detail: str = "") -> ComparisonEvidence:
    return ComparisonEvidence(codes=codes, detail=detail)


def _observation_codes(entry: InventoryEntry) -> tuple[str, ...]:
    if entry.observation is ObservationState.UNSTABLE:
        return ("UNSTABLE_ENTRY",)
    if entry.observation is ObservationState.ERROR:
        return ("ERROR_ENTRY",)
    return ()


def _permission_difference(master: InventoryEntry,
                           reference: InventoryEntry) -> tuple[AuxiliaryDifference, ...]:
    if master.kind not in (EntryKind.FILE, EntryKind.DIRECTORY):
        return ()
    if master.metadata.mode == reference.metadata.mode:
        return ()
    return (
        AuxiliaryDifference(
            "PERMISSIONS",
            f"master={master.metadata.mode:o},reference={reference.metadata.mode:o}",
        ),
    )


def _compare_pair(master: InventoryEntry,
                  reference: InventoryEntry) -> ComparisonResult:
    path = master.relative_path
    if master.kind is not reference.kind:
        return ComparisonResult(path, ComparisonOutcome.TYPE_CONFLICT)

    observation_codes = _observation_codes(master) + _observation_codes(reference)
    auxiliary = _permission_difference(master, reference)
    if observation_codes:
        return ComparisonResult(
            path,
            ComparisonOutcome.NOT_COMPARABLE,
            auxiliary=auxiliary,
            evidence=_evidence(tuple(dict.fromkeys(observation_codes))),
        )

    if master.kind is EntryKind.SYMLINK:
        if not master.link_target or not reference.link_target:
            return ComparisonResult(
                path,
                ComparisonOutcome.NOT_COMPARABLE,
                auxiliary=auxiliary,
                evidence=_evidence(("SYMLINK_TARGET_ERROR",)),
            )
        outcome = (
            ComparisonOutcome.IDENTICAL
            if master.link_target == reference.link_target
            else ComparisonOutcome.CONTENT_DIFFERENT
        )
        return ComparisonResult(path, outcome, auxiliary=auxiliary)

    if master.kind is EntryKind.DIRECTORY:
        return ComparisonResult(path, ComparisonOutcome.IDENTICAL, auxiliary=auxiliary)

    if master.fingerprint is None or reference.fingerprint is None:
        return ComparisonResult(
            path,
            ComparisonOutcome.NOT_COMPARABLE,
            auxiliary=auxiliary,
            evidence=_evidence(("HASH_UNAVAILABLE",)),
        )
    if (
        master.fingerprint.algorithm != "sha256"
        or reference.fingerprint.algorithm != "sha256"
    ):
        return ComparisonResult(
            path,
            ComparisonOutcome.NOT_COMPARABLE,
            auxiliary=auxiliary,
            evidence=_evidence(("HASH_UNAVAILABLE",)),
        )
    outcome = (
        ComparisonOutcome.IDENTICAL
        if master.fingerprint.value == reference.fingerprint.value
        else ComparisonOutcome.CONTENT_DIFFERENT
    )
    return ComparisonResult(path, outcome, auxiliary=auxiliary)


def compare_entries(master: InventoryEntry | None,
                    reference: InventoryEntry | None) -> ComparisonResult | None:
    if master is None and reference is None:
        return None
    if master is None:
        assert reference is not None
        if reference.observation in _NOT_COMPARABLE_OBSERVATIONS:
            return ComparisonResult(
                reference.relative_path,
                ComparisonOutcome.NOT_COMPARABLE,
                evidence=_evidence(_observation_codes(reference)),
            )
        return ComparisonResult(reference.relative_path, ComparisonOutcome.ONLY_REFERENCE)
    if reference is None:
        if master.observation in _NOT_COMPARABLE_OBSERVATIONS:
            return ComparisonResult(
                master.relative_path,
                ComparisonOutcome.NOT_COMPARABLE,
                evidence=_evidence(_observation_codes(master)),
            )
        return ComparisonResult(master.relative_path, ComparisonOutcome.ONLY_MASTER)
    return _compare_pair(master, reference)


def compare_inventories(
    master_entries: Iterable[InventoryEntry],
    reference_entries: Iterable[InventoryEntry],
) -> tuple[ComparisonResult, ...]:
    master: dict[str, InventoryEntry] = {}
    reference: dict[str, InventoryEntry] = {}
    for entry in master_entries:
        path = entry.relative_path.value
        if path in master:
            raise ValueError(f"duplicate master inventory identity: {path}")
        master[path] = entry
    for entry in reference_entries:
        path = entry.relative_path.value
        if path in reference:
            raise ValueError(f"duplicate reference inventory identity: {path}")
        reference[path] = entry

    paths = sorted(set(master) | set(reference))
    blocked_roots: list[str] = []
    for path in paths:
        left = master.get(path)
        right = reference.get(path)
        if left is None or right is None or left.kind is right.kind:
            continue
        if left.kind is EntryKind.DIRECTORY or right.kind is EntryKind.DIRECTORY:
            blocked_roots.append(path)

    results: list[ComparisonResult] = []
    for path in paths:
        if any(path.startswith(root + "/") for root in blocked_roots):
            results.append(ComparisonResult(
                RelativePath(path),
                ComparisonOutcome.NOT_COMPARABLE,
                evidence=_evidence(("ANCESTOR_TYPE_CONFLICT",)),
            ))
            continue
        result = compare_entries(master.get(path), reference.get(path))
        if result is not None:
            results.append(result)
    return tuple(results)
