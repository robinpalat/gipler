"""Hierarchical destination reservation and ownership tests."""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from gipler_engine.application.operations.execution import (
    _claim_target,
    _release_target,
    new_target_owner,
)
from gipler_engine.application.operations.target_reservations import (
    ReservationOwner,
    TargetReservationRegistry,
)


def _registry() -> TargetReservationRegistry:
    return TargetReservationRegistry()


def test_identical_and_parent_child_reservations_conflict(tmp_path) -> None:
    registry = _registry()
    owner = registry.new_owner()
    root = str(tmp_path / "tree")
    child = str(tmp_path / "tree" / "a.txt")
    assert registry.claim(root, owner) is True
    try:
        assert registry.claim(root, registry.new_owner()) is False
        assert registry.claim(root, None) is False
        assert registry.claim(child, registry.new_owner()) is False
        assert registry.claim(child, None) is False
    finally:
        assert registry.release(root, owner) is True


def test_sibling_reservations_do_not_conflict(tmp_path) -> None:
    registry = _registry()
    owner = registry.new_owner()
    first = str(tmp_path / "tree" / "a.txt")
    sibling = str(tmp_path / "tree" / "b.txt")
    other_branch = str(tmp_path / "tree" / "abc")
    assert registry.claim(first, owner) is True
    assert registry.claim(sibling, owner) is True
    assert registry.claim(other_branch, owner) is True
    assert registry.release(first, owner) is True
    assert registry.release(sibling, owner) is True
    assert registry.release(other_branch, owner) is True


def test_component_boundary_does_not_use_text_prefixes(tmp_path) -> None:
    registry = _registry()
    owner = registry.new_owner()
    compact = str(tmp_path / "tree" / "a")
    longer = str(tmp_path / "tree" / "abc")
    assert registry.claim(compact, owner) is True
    assert registry.claim(longer, owner) is True
    assert registry.release(compact, owner) is True
    assert registry.release(longer, owner) is True


def test_relative_and_absolute_forms_normalize_to_the_same_target(tmp_path) -> None:
    registry = _registry()
    owner = registry.new_owner()
    target = tmp_path / "tree" / "a.txt"
    absolute = str(target)
    relative = os.path.relpath(target, os.getcwd())
    assert registry.claim(absolute, owner) is True
    try:
        assert registry.claim(relative, registry.new_owner()) is False
    finally:
        assert registry.release(absolute, owner) is True


def test_tree_and_file_reservations_conflict(tmp_path) -> None:
    registry = _registry()
    tree_owner = registry.new_owner()
    file_owner = registry.new_owner()
    tree = str(tmp_path / "tree")
    file = str(tmp_path / "tree" / "a.txt")
    assert registry.reserve_subtree(tree, tree_owner) is True
    try:
        assert registry.claim(file, file_owner) is False
        assert registry.claim(file, None) is False
    finally:
        assert registry.release(tree, tree_owner) is True


def test_child_reservation_with_same_owner_is_allowed(tmp_path) -> None:
    registry = _registry()
    owner = registry.new_owner()
    tree = str(tmp_path / "tree")
    child = str(tmp_path / "tree" / "a.txt")
    assert registry.reserve_subtree(tree, owner) is True
    try:
        assert registry.claim(child, owner) is True
        assert registry.release(child, owner) is True
        assert registry.release(tree, owner) is True
    finally:
        registry.release(tree, owner)


def test_external_or_wrong_owner_cannot_enter_or_release(tmp_path) -> None:
    registry = _registry()
    owner = registry.new_owner()
    wrong = registry.new_owner()
    forged = ReservationOwner("forged")
    tree = str(tmp_path / "tree")
    child = str(tmp_path / "tree" / "a.txt")
    assert registry.reserve_subtree(tree, owner) is True
    try:
        assert registry.claim(child, None) is False
        assert registry.claim(child, wrong) is False
        assert registry.claim(child, forged) is False
        assert registry.release(tree, wrong) is False
        assert registry.release(tree, forged) is False
        assert registry.release(tree, None) is False
        assert registry.claim(child, owner) is True
        assert registry.release(child, owner) is True
    finally:
        assert registry.release(tree, owner) is True


def test_reserve_subtree_requires_ownership(tmp_path) -> None:
    registry = _registry()
    tree = str(tmp_path / "tree")
    assert registry.reserve_subtree(tree, None) is False
    owner = registry.new_owner()
    assert registry.reserve_subtree(tree, owner) is True
    assert registry.release(tree, owner) is True


def test_release_on_exception_path_is_safe(tmp_path) -> None:
    registry = _registry()
    owner = registry.new_owner()
    tree = str(tmp_path / "tree")
    assert registry.reserve_subtree(tree, owner) is True
    with pytest.raises(RuntimeError):
        try:
            registry.claim(str(tmp_path / "tree" / "a.txt"), owner)
            raise RuntimeError("operation failed")
        finally:
            assert registry.release(tree, owner) is True
    assert registry.active_paths() == ()


def test_existing_execution_claim_api_supports_owner_and_legacy_ownership(
    tmp_path,
) -> None:
    owner = new_target_owner()
    root = str(tmp_path / "claimed-tree")
    child = str(tmp_path / "claimed-tree" / "file.txt")
    assert _claim_target(root, owner) is True
    try:
        assert _claim_target(child, owner) is True
        assert _release_target(child, owner) is True
        assert _claim_target(child, None) is False
        assert _release_target(root, None) is False
    finally:
        assert _release_target(root, owner) is True


def test_concurrent_reservations_are_serialized(tmp_path) -> None:
    registry = _registry()
    root = str(tmp_path / "tree")
    external = registry.new_owner()

    def claim_root():
        return registry.claim(root, external)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: claim_root(), range(2)))
    assert sorted(results) == [False, True]
    winners = [index for index, value in enumerate(results) if value]
    assert winners == [0] or winners == [1]
    assert registry.release(root, external) is True
