"""Tree manifest planning tests using controlled captures only."""
from __future__ import annotations

from pathlib import Path

import pytest

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.membership import EffectiveInventory
from gipler_engine.application.operations.planning import OperationPlanningService
from gipler_engine.contracts.errors import Blocked
from gipler_engine.domain.analysis.captures import (
    CaptureResult,
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.comparison.results import (
    ComparisonOutcome,
    ComparisonResult,
)
from gipler_engine.domain.inventory.entries import (
    EntryKind,
    InventoryEntry,
    ObservationState,
)
from gipler_engine.domain.inventory.values import ContentFingerprint, EntryMetadata
from gipler_engine.domain.operations.plan import OperationDirection, OperationKind
from gipler_engine.domain.operations.tree import (
    TreeEligibility,
    TreeElementRole,
)
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.domain.shared.ids import ReferenceId, RevisionId, RootId, WorkspaceId
from gipler_engine.domain.shared.paths import RelativePath


def _entry(
    path: str,
    kind: EntryKind = EntryKind.FILE,
    *,
    root_id: str = "master",
    fingerprint: str | None = None,
    observation: ObservationState = ObservationState.STABLE,
    link_target: str = "",
) -> InventoryEntry:
    has_fingerprint = (
        kind is EntryKind.FILE
        and observation is ObservationState.STABLE
        and fingerprint != ""
    )
    return InventoryEntry(
        root_id=RootId(root_id),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(
            size=len(path), mode=0o644, mtime=1.0, link_target=link_target
        ),
        fingerprint=(
            ContentFingerprint("sha256", fingerprint or f"hash:{path}")
            if has_fingerprint else None
        ),
        link_target=link_target,
        observation=observation,
    )


def _capture(
    entries: tuple[InventoryEntry, ...],
    root_id: str,
    *,
    status: CaptureStatus = CaptureStatus.COMPLETE,
    capture_id: str = "cap",
) -> InventoryCapture:
    result = CaptureResult(
        root_id=RootId(root_id),
        status=status,
        availability=RootAvailability.AVAILABLE,
        started_at="start",
        finished_at="end",
        capture_id=capture_id,
    )
    return InventoryCapture(
        RootId(root_id), RevisionId("rev-1"), result, entries
    )


def _effective(
    master_original: tuple[InventoryEntry, ...],
    master_effective: tuple[InventoryEntry, ...],
    reference_original: tuple[InventoryEntry, ...],
    reference_effective: tuple[InventoryEntry, ...],
    *,
    indeterminate: tuple[str, ...] = (),
    excluded: tuple[str, ...] = (),
    rules_revision_id: str = "rules-1",
    master_status: CaptureStatus = CaptureStatus.COMPLETE,
    reference_status: CaptureStatus = CaptureStatus.COMPLETE,
) -> EffectiveInventory:
    master_capture = _capture(
        master_original, "master", status=master_status, capture_id="cap-master"
    )
    reference_capture = _capture(
        reference_original, "ref-1", status=reference_status, capture_id="cap-ref"
    )
    return EffectiveInventory(
        workspace_id=WorkspaceId("ws"),
        reference_id=ReferenceId("ref-1"),
        master_capture=master_capture,
        reference_capture=reference_capture,
        master_entries=master_effective,
        reference_entries=reference_effective,
        indeterminate_paths=tuple(RelativePath(path) for path in indeterminate),
        excluded_paths=tuple(RelativePath(path) for path in excluded),
        rules_revision_id=rules_revision_id,
    )


def _plan(
    effective: EffectiveInventory,
    root: str = "tree",
    *,
    direction: OperationDirection = OperationDirection.MASTER_TO_REFERENCE,
    comparisons: tuple[ComparisonResult, ...] | None = None,
):
    if comparisons is None:
        comparisons = ComparisonService().compare_effective(effective)
    return OperationPlanningService().prepare_tree(
        effective,
        comparisons,
        "analysis-1",
        "ws",
        "ref-1",
        root_path=root,
        direction=direction,
        source_root_path="/master" if direction is OperationDirection.MASTER_TO_REFERENCE else "/ref",
        destination_root_path="/ref" if direction is OperationDirection.MASTER_TO_REFERENCE else "/master",
    )


def _forward_case(
    master: tuple[InventoryEntry, ...],
    reference: tuple[InventoryEntry, ...] = (),
    **kwargs,
) -> EffectiveInventory:
    return _effective(master, master, reference, reference, **kwargs)


def _reverse_case(
    master: tuple[InventoryEntry, ...] = (),
    reference: tuple[InventoryEntry, ...] = (),
    **kwargs,
) -> EffectiveInventory:
    return _effective(master, master, reference, reference, **kwargs)


def test_expands_directory_from_inventory_and_builds_structural_directories() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/a", EntryKind.DIRECTORY),
        _entry("tree/a/file.txt"),
        _entry("tree/root.txt"),
    )
    plan = _plan(_forward_case(master))
    assert plan.executable is True
    assert [item.relative_path.value for item in plan.elements] == [
        "tree", "tree/a", "tree/a/file.txt", "tree/root.txt",
    ]
    assert plan.elements[0].role is TreeElementRole.ROOT
    assert plan.elements[1].role is TreeElementRole.STRUCTURAL_DIRECTORY
    assert plan.file_count == 2
    assert plan.structural_directory_count == 1
    assert plan.empty_directory_count == 0
    assert {item.relative_path.value for item in plan.eligible_files} == {
        "tree/a/file.txt", "tree/root.txt",
    }
    assert [item.kind for item in plan.file_operations] == [
        OperationKind.COPY_NEW, OperationKind.COPY_NEW,
    ]
    assert all(item.precondition.create_parent_directories for item in plan.file_operations)


def test_preserves_empty_directories_and_supports_empty_only_trees() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/empty", EntryKind.DIRECTORY),
        _entry("tree/nested", EntryKind.DIRECTORY),
    )
    plan = _plan(_forward_case(master))
    assert plan.executable is True
    assert plan.file_count == 0
    assert plan.empty_directory_count == 2
    assert {item.relative_path.value for item in plan.eligible_empty_directories} == {
        "tree/empty", "tree/nested",
    }
    assert plan.structural_directory_count == 0
    assert plan.blocked_count == 0

    root_only = _plan(_forward_case((_entry("tree", EntryKind.DIRECTORY),)))
    assert root_only.executable is True
    assert root_only.file_count == 0
    assert root_only.empty_directory_count == 1


def test_regular_files_are_eligible_only_with_stable_sha256() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/good.txt"),
        _entry("tree/unstable.txt", observation=ObservationState.UNSTABLE),
        _entry("tree/no-hash.txt", fingerprint=""),
    )
    plan = _plan(_forward_case(master))
    by_path = {item.relative_path.value: item for item in plan.elements}
    assert by_path["tree/good.txt"].eligibility is TreeEligibility.ELIGIBLE
    assert by_path["tree/unstable.txt"].eligibility is TreeEligibility.BLOCKED
    assert by_path["tree/no-hash.txt"].eligibility is TreeEligibility.BLOCKED
    assert plan.file_count == 1
    assert plan.executable is True


def test_inherited_exclusion_and_latent_rules_are_explained_without_creating_elements() -> None:
    master_original = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/vendor", EntryKind.DIRECTORY),
        _entry("tree/vendor/lib.txt"),
        _entry("tree/keep.txt"),
    )
    master_effective = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/keep.txt"),
    )
    effective = _effective(
        master_original,
        master_effective,
        (),
        (),
        indeterminate=("tree/vendor", "tree/latent/missing"),
    )
    plan = _plan(effective)
    by_path = {item.relative_path.value: item for item in plan.elements}
    assert by_path["tree/vendor"].eligibility is TreeEligibility.INDETERMINATE
    assert by_path["tree/vendor/lib.txt"].eligibility is TreeEligibility.INDETERMINATE
    assert by_path["tree/keep.txt"].eligibility is TreeEligibility.ELIGIBLE
    assert "tree/latent/missing" not in by_path
    assert plan.indeterminate_count == 2
    assert plan.executable is True
    assert plan.file_operations[0].relative_path.value == "tree/keep.txt"


def test_reference_exclusions_are_excluded_not_blocked() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/secret.txt"),
        _entry("tree/public.txt"),
    )
    effective = _forward_case(
        master,
        excluded=("tree/secret.txt",),
    )
    plan = _plan(effective)
    by_path = {item.relative_path.value: item for item in plan.elements}
    assert by_path["tree/secret.txt"].eligibility is TreeEligibility.EXCLUDED
    assert by_path["tree/public.txt"].eligibility is TreeEligibility.ELIGIBLE
    assert plan.excluded_count == 1
    assert plan.file_count == 1
    assert plan.executable is True


def test_descendant_symlink_blocks_only_that_element() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/link", EntryKind.SYMLINK, link_target="target"),
        _entry("tree/file.txt"),
    )
    plan = _plan(_forward_case(master))
    by_path = {item.relative_path.value: item for item in plan.elements}
    assert by_path["tree/link"].role is TreeElementRole.SYMLINK
    assert by_path["tree/link"].eligibility is TreeEligibility.BLOCKED
    assert by_path["tree/file.txt"].eligibility is TreeEligibility.ELIGIBLE
    assert plan.blocked_count == 1
    assert plan.file_count == 1
    assert plan.executable is True


def test_symlink_root_blocks_the_whole_tree() -> None:
    plan = _plan(_forward_case((
        _entry("tree", EntryKind.SYMLINK, link_target="outside"),
    )))
    assert plan.executable is False
    assert plan.elements[0].role is TreeElementRole.SYMLINK
    assert plan.elements[0].eligibility is TreeEligibility.BLOCKED
    assert plan.file_operations == ()
    assert "symlink" in " ".join(plan.blockers).lower()


def test_type_conflict_blocks_only_the_conflicting_branch() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/conflict"),
        _entry("tree/good.txt"),
    )
    comparisons = (
        ComparisonResult(RelativePath("tree/conflict"), ComparisonOutcome.TYPE_CONFLICT),
        ComparisonResult(RelativePath("tree/good.txt"), ComparisonOutcome.ONLY_MASTER),
    )
    plan = _plan(_forward_case(master), comparisons=comparisons)
    by_path = {item.relative_path.value: item for item in plan.elements}
    assert by_path["tree/conflict"].eligibility is TreeEligibility.BLOCKED
    assert by_path["tree/good.txt"].eligibility is TreeEligibility.ELIGIBLE
    assert plan.file_count == 1
    assert plan.blocked_count == 1
    assert plan.executable is True


def test_incomplete_capture_blocks_planning() -> None:
    master = (_entry("tree", EntryKind.DIRECTORY),)
    effective = _forward_case(master, master_status=CaptureStatus.PARTIAL)
    with pytest.raises(Blocked):
        _plan(effective)


def test_excluded_or_indeterminate_root_has_no_tree() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/file.txt"),
    )
    indeterminate = _plan(_forward_case(master, indeterminate=("tree",)))
    assert indeterminate.executable is False
    assert indeterminate.elements[0].eligibility is TreeEligibility.INDETERMINATE
    assert indeterminate.file_operations == ()

    excluded = _forward_case(master, excluded=("tree",))
    plan = _plan(excluded)
    assert plan.executable is False
    assert plan.elements[0].eligibility is TreeEligibility.EXCLUDED


def test_missing_source_root_and_existing_destination_root_are_blocked() -> None:
    missing = _plan(_forward_case(()))
    assert missing.executable is False
    assert missing.elements[0].eligibility is TreeEligibility.BLOCKED
    assert "missing" in " ".join(missing.blockers).lower()

    existing = _forward_case(
        (_entry("tree", EntryKind.DIRECTORY), _entry("tree/file.txt")),
        (_entry("tree", EntryKind.DIRECTORY),),
    )
    plan = _plan(existing)
    assert plan.executable is False
    assert plan.elements[0].eligibility is TreeEligibility.BLOCKED
    assert "already exists" in " ".join(plan.blockers).lower()


def test_mixed_manifest_keeps_excluded_indeterminate_and_blocked_separate() -> None:
    master_original = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/keep.txt"),
        _entry("tree/vendor", EntryKind.DIRECTORY),
        _entry("tree/vendor/lib.txt"),
        _entry("tree/link", EntryKind.SYMLINK, link_target="target"),
        _entry("tree/secret.txt"),
    )
    master_effective = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/keep.txt"),
        _entry("tree/secret.txt"),
    )
    effective = _effective(
        master_original,
        master_effective,
        (),
        (),
        indeterminate=("tree/vendor",),
        excluded=("tree/secret.txt",),
    )
    plan = _plan(effective)
    by_path = {item.relative_path.value: item for item in plan.elements}
    assert by_path["tree/keep.txt"].eligibility is TreeEligibility.ELIGIBLE
    assert by_path["tree/vendor"].eligibility is TreeEligibility.INDETERMINATE
    assert by_path["tree/secret.txt"].eligibility is TreeEligibility.EXCLUDED
    assert by_path["tree/link"].eligibility is TreeEligibility.BLOCKED
    assert plan.file_count == 1
    assert plan.indeterminate_count == 2
    assert plan.excluded_count == 1
    assert plan.blocked_count == 1
    assert plan.executable is True


def test_tree_without_eligible_children_is_not_executable() -> None:
    effective = _forward_case(
        (
            _entry("tree", EntryKind.DIRECTORY),
            _entry("tree/secret.txt"),
        ),
        excluded=("tree/secret.txt",),
    )
    plan = _plan(effective)
    assert plan.executable is False
    assert plan.file_count == 0
    assert plan.excluded_count == 1
    assert plan.blockers


def test_manifest_is_deterministic_and_changes_with_membership_revision() -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/a.txt"),
        _entry("tree/b.txt"),
    )
    effective = _forward_case(master)
    first = _plan(effective)
    second = _plan(effective)
    assert first.tree_id == second.tree_id
    assert first.manifest_digest == second.manifest_digest
    assert [item.canonical() for item in first.elements] == [
        item.canonical() for item in second.elements
    ]
    assert first.file_operation_ids == second.file_operation_ids

    changed = _forward_case(master, rules_revision_id="rules-2")
    third = _plan(changed)
    assert third.manifest_digest != first.manifest_digest

    changed_hash = _forward_case((
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/a.txt", fingerprint="other-hash"),
        _entry("tree/b.txt"),
    ))
    fourth = _plan(changed_hash)
    assert fourth.manifest_digest != first.manifest_digest


def test_reverse_direction_builds_incorporation_references() -> None:
    reference = (
        _entry("tree", EntryKind.DIRECTORY, root_id="ref-1"),
        _entry("tree/file.txt", root_id="ref-1"),
    )
    effective = _reverse_case(reference=reference)
    plan = _plan(
        effective,
        direction=OperationDirection.REFERENCE_TO_MASTER,
    )
    assert plan.executable is True
    assert plan.file_count == 1
    assert plan.file_operations[0].kind is OperationKind.INCORPORATE_NEW
    assert plan.source_root_id == RootId("ref-1")
    assert plan.destination_root_id == RootId("master")
    assert plan.file_operations[0].relative_path.value == "tree/file.txt"


def test_planning_does_not_touch_the_filesystem(tmp_path: Path) -> None:
    master = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/file.txt"),
    )
    plan = _plan(_forward_case(master))
    assert plan.executable is True
    assert not (tmp_path / "tree").exists()
    assert not (tmp_path / "master").exists()


def test_reverse_manifest_keeps_reference_exclusions_and_master_indeterminate() -> None:
    reference_original = (
        _entry("tree", EntryKind.DIRECTORY, root_id="ref-1"),
        _entry("tree/secret.txt", root_id="ref-1"),
        _entry("tree/hidden.txt", root_id="ref-1"),
        _entry("tree/keep.txt", root_id="ref-1"),
    )
    reference_effective = (
        _entry("tree", EntryKind.DIRECTORY, root_id="ref-1"),
        _entry("tree/hidden.txt", root_id="ref-1"),
        _entry("tree/keep.txt", root_id="ref-1"),
    )
    effective = _effective(
        (),
        (),
        reference_original,
        reference_effective,
        excluded=("tree/secret.txt",),
        indeterminate=("tree/hidden.txt",),
    )
    plan = _plan(
        effective,
        direction=OperationDirection.REFERENCE_TO_MASTER,
    )
    by_path = {item.relative_path.value: item for item in plan.elements}
    assert by_path["tree/secret.txt"].eligibility is TreeEligibility.EXCLUDED
    assert by_path["tree/hidden.txt"].eligibility is TreeEligibility.INDETERMINATE
    assert by_path["tree/keep.txt"].eligibility is TreeEligibility.ELIGIBLE
    assert plan.excluded_count == 1
    assert plan.indeterminate_count == 1
    assert plan.file_count == 1
    assert plan.file_operations[0].kind is OperationKind.INCORPORATE_NEW
    assert plan.executable is True
