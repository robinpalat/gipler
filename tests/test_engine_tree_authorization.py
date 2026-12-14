"""Lifecycle and explicit authorization tests for tree manifests."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.operations.planning import (
    OperationPlanStore,
    OperationPlanningService,
)
from gipler_engine.application.operations.tree_authorization import (
    TreeOperationAuthorizationService,
)
from gipler_engine.contracts.errors import Blocked, StaleRevision
from gipler_engine.domain.analysis.captures import CaptureResult
from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.operations.plan import OperationDirection, PlanState
from gipler_engine.domain.operations.tree import TreeEligibility
from gipler_engine.domain.shared.paths import RelativePath

from .test_engine_tree_planning import (
    _effective,
    _entry,
    _forward_case,
)


def _prepare(
    effective,
    *,
    store: OperationPlanStore | None = None,
    root: str = "tree",
    direction: OperationDirection = OperationDirection.MASTER_TO_REFERENCE,
    analysis_id: str = "analysis-1",
    source_root_path: str = "/master",
    destination_root_path: str = "/ref",
):
    store = store or OperationPlanStore()
    planning = OperationPlanningService(store)
    tree = planning.prepare_tree(
        effective,
        ComparisonService().compare_effective(effective),
        analysis_id,
        "ws",
        "ref-1",
        root_path=root,
        direction=direction,
        source_root_path=source_root_path,
        destination_root_path=destination_root_path,
    )
    return store, planning, tree


def _basic():
    return _forward_case((
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/a.txt"),
        _entry("tree/b.txt"),
    ))


def test_tree_plan_is_stored_and_recoverable() -> None:
    store, planning, tree = _prepare(_basic())
    assert planning.get_tree(tree.tree_id) == tree
    assert store.get_tree(tree.tree_id) == tree
    assert tree.state is PlanState.DRAFT
    assert tree.authorization is None


def test_authorization_covers_exact_eligible_manifest() -> None:
    store, _planning, tree = _prepare(_basic())
    service = TreeOperationAuthorizationService(store)

    authorization = service.authorize(tree.tree_id)

    stored = store.get_tree(tree.tree_id)
    assert stored.state is PlanState.AUTHORIZED
    assert stored.authorization == authorization
    assert stored.manifest_digest == tree.manifest_digest
    assert stored.elements == tree.elements
    assert stored.file_operations == tree.file_operations
    assert authorization.tree_id == tree.tree_id
    assert authorization.manifest_digest == tree.manifest_digest
    assert authorization.direction is OperationDirection.MASTER_TO_REFERENCE
    assert authorization.root_relative_path == RelativePath("tree")
    assert authorization.workspace_id == tree.workspace_id
    assert authorization.reference_id == tree.reference_id
    assert authorization.source_root_path == "/master"
    assert authorization.destination_root_path == "/ref"
    assert authorization.authorized_file_operation_ids == tree.file_operation_ids
    assert authorization.authorized_element_paths == tuple(
        element.relative_path.value
        for element in tree.elements
        if element.eligibility is TreeEligibility.ELIGIBLE
    )
    assert authorization.authorized_structural_directories == ()
    assert authorization.authorized_empty_directories == ()


def test_non_executable_plan_is_rejected() -> None:
    store, _planning, tree = _prepare(_forward_case(()))
    service = TreeOperationAuthorizationService(store)
    assert tree.executable is False
    with pytest.raises(Blocked):
        service.authorize(tree.tree_id)


def test_root_blocked_plan_is_rejected_even_with_other_content() -> None:
    effective = _forward_case(
        (
            _entry("tree", EntryKind.DIRECTORY),
            _entry("tree/file.txt"),
        ),
        (_entry("tree", EntryKind.DIRECTORY),),
    )
    store, _planning, tree = _prepare(effective)
    assert tree.executable is False
    assert tree.blockers
    with pytest.raises(Blocked):
        TreeOperationAuthorizationService(store).authorize(tree.tree_id)


def test_authorization_excludes_blocked_excluded_and_indeterminate_elements() -> None:
    master_original = (
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/keep.txt"),
        _entry("tree/link", EntryKind.SYMLINK, link_target="target"),
        _entry("tree/secret.txt"),
        _entry("tree/vendor", EntryKind.DIRECTORY),
        _entry("tree/vendor/lib.txt"),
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
    store, _planning, tree = _prepare(effective)
    assert tree.executable is True
    authorization = TreeOperationAuthorizationService(store).authorize(tree.tree_id)
    assert authorization.authorized_element_paths == (
        "tree",
        "tree/keep.txt",
    )
    assert "tree/link" not in authorization.authorized_element_paths
    assert "tree/secret.txt" not in authorization.authorized_element_paths
    assert "tree/vendor" not in authorization.authorized_element_paths
    assert authorization.authorized_file_operation_ids == tree.file_operation_ids


def test_digest_mismatch_is_rejected() -> None:
    store, _planning, tree = _prepare(_basic())
    service = TreeOperationAuthorizationService(store)
    with pytest.raises(StaleRevision):
        service.authorize(tree.tree_id, expected_digest="wrong-digest")


def test_membership_invalidation_makes_authorization_impossible() -> None:
    store, planning, tree = _prepare(_basic())
    authorization = TreeOperationAuthorizationService(store).authorize(tree.tree_id)
    planning.invalidate_for_workspace("ws", "ref-1", "membership changed")
    assert store.get_tree(tree.tree_id).state is PlanState.STALE
    with pytest.raises(StaleRevision):
        TreeOperationAuthorizationService(store).authorize(tree.tree_id)
    assert TreeOperationAuthorizationService(store).validate(
        authorization
    ) is False


def test_invalidation_by_analysis_capture_and_roots_changes_the_manifest() -> None:
    store, _planning, first = _prepare(_basic())
    service = TreeOperationAuthorizationService(store)
    authorization = service.authorize(first.tree_id)

    changed_analysis = _prepare(_basic(), store=store, analysis_id="analysis-2")
    assert changed_analysis[2].manifest_digest != first.manifest_digest
    assert changed_analysis[2].tree_id != first.tree_id
    assert service.validate(authorization, tree_id=changed_analysis[2].tree_id) is False

    effective = _basic()
    changed_capture = replace(
        effective,
        master_capture=replace(
            effective.master_capture,
            result=replace(
                effective.master_capture.result, capture_id="cap-master-2"
            ),
        ),
    )
    changed = _prepare(changed_capture, store=store)
    assert changed[2].manifest_digest != first.manifest_digest
    assert service.validate(authorization, tree_id=changed[2].tree_id) is False

    changed_roots = _prepare(
        _basic(), store=store, source_root_path="/other-master"
    )
    assert changed_roots[2].manifest_digest != first.manifest_digest
    assert service.validate(authorization, tree_id=changed_roots[2].tree_id) is False


def test_invalidation_by_direction_and_operation_set_changes_the_manifest() -> None:
    store, _planning, first = _prepare(_basic())
    service = TreeOperationAuthorizationService(store)
    authorization = service.authorize(first.tree_id)

    reverse = _prepare(
        _basic(),
        store=store,
        direction=OperationDirection.REFERENCE_TO_MASTER,
        source_root_path="/ref",
        destination_root_path="/master",
    )
    assert reverse[2].manifest_digest != first.manifest_digest
    assert reverse[2].direction is OperationDirection.REFERENCE_TO_MASTER
    assert service.validate(authorization, tree_id=reverse[2].tree_id) is False
    with pytest.raises(StaleRevision):
        service.authorize(
            reverse[2].tree_id, expected_digest=authorization.manifest_digest
        )

    extra = _prepare(_forward_case((
        _entry("tree", EntryKind.DIRECTORY),
        _entry("tree/a.txt"),
        _entry("tree/b.txt"),
        _entry("tree/c.txt"),
    )), store=store)
    assert extra[2].manifest_digest != first.manifest_digest
    assert service.validate(authorization, tree_id=extra[2].tree_id) is False


def test_authorization_cannot_be_reused_for_another_manifest() -> None:
    store, _planning, first = _prepare(_basic())
    service = TreeOperationAuthorizationService(store)
    authorization = service.authorize(first.tree_id)
    other = _prepare(_basic(), store=store, analysis_id="analysis-2")[2]
    assert service.validate(authorization, tree_id=other.tree_id) is False
    with pytest.raises(StaleRevision):
        service.authorize(other.tree_id, expected_digest=authorization.manifest_digest)


def test_repeated_same_manifest_authorization_is_idempotent() -> None:
    store, _planning, tree = _prepare(_basic())
    service = TreeOperationAuthorizationService(store)
    first = service.authorize(tree.tree_id)
    second = service.authorize(tree.tree_id)
    assert first.authorization_id == second.authorization_id
    assert store.get_tree(tree.tree_id).authorization == first


def test_plan_and_authorization_have_no_physical_effects(tmp_path: Path) -> None:
    store, _planning, tree = _prepare(_basic())
    service = TreeOperationAuthorizationService(store)
    service.authorize(tree.tree_id)
    assert not (tmp_path / "tree").exists()
    assert not (tmp_path / "master").exists()
    assert not (tmp_path / "ref").exists()
