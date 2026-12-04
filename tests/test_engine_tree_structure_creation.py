"""Safe structural directory creation tests."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from gipler_engine.application.operations.target_reservations import (
    ReservationOwner,
    TargetReservationRegistry,
)
from gipler_engine.application.operations.tree_structure import (
    TreeStructureCreationService,
)
from gipler_engine.contracts.directory_creation import (
    DirectoryCreationError,
    DirectoryPreparation,
)
from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.operations.plan import OperationDirection, PlanState
from gipler_engine.domain.operations.tree import (
    PlannedTreeOperation,
    TreeAuthorization,
    TreeElement,
    TreeElementRole,
    TreeEligibility,
)
from gipler_engine.domain.shared.ids import (
    AnalysisId,
    ReferenceId,
    RootId,
    WorkspaceId,
)
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.infrastructure.publishing.directory_creator import (
    SafeDirectoryCreator,
)


def _element(path: str, role: TreeElementRole) -> TreeElement:
    return TreeElement(
        relative_path=RelativePath(path),
        kind=EntryKind.DIRECTORY,
        role=role,
        eligibility=TreeEligibility.ELIGIBLE,
    )


def _tree(
    ref: Path,
    *,
    structural: tuple[str, ...] = (),
    empty: tuple[str, ...] = (),
    root_empty: bool | None = None,
) -> PlannedTreeOperation:
    if root_empty is None:
        root_empty = not structural and not empty
    elements = [_element("tree", TreeElementRole.ROOT)]
    elements.extend(_element(path, TreeElementRole.STRUCTURAL_DIRECTORY) for path in structural)
    elements.extend(_element(path, TreeElementRole.EMPTY_DIRECTORY) for path in empty)
    structural_auth = tuple(["tree", *structural]) if not root_empty else tuple(structural)
    empty_auth = tuple(empty) if not root_empty else tuple(["tree", *empty])
    auth = TreeAuthorization(
        authorization_id="auth-1",
        tree_id="tree-1",
        manifest_digest="digest-1",
        workspace_id=WorkspaceId("ws"),
        reference_id=ReferenceId("ref-1"),
        analysis_id=AnalysisId("analysis-1"),
        direction=OperationDirection.MASTER_TO_REFERENCE,
        root_relative_path=RelativePath("tree"),
        source_root_id=RootId("master"),
        destination_root_id=RootId("ref-1"),
        source_root_path="/master",
        destination_root_path=str(ref),
        master_capture_id="cap-master",
        reference_capture_id="cap-ref",
        rules_revision_id="rules-1",
        authorized_structural_directories=structural_auth,
        authorized_empty_directories=empty_auth,
    )
    return PlannedTreeOperation(
        tree_id="tree-1",
        workspace_id=WorkspaceId("ws"),
        reference_id=ReferenceId("ref-1"),
        analysis_id=AnalysisId("analysis-1"),
        direction=OperationDirection.MASTER_TO_REFERENCE,
        root_relative_path=RelativePath("tree"),
        source_root_id=RootId("master"),
        destination_root_id=RootId("ref-1"),
        source_root_path="/master",
        destination_root_path=str(ref),
        master_capture_id="cap-master",
        reference_capture_id="cap-ref",
        rules_revision_id="rules-1",
        elements=tuple(elements),
        manifest_digest="digest-1",
        state=PlanState.AUTHORIZED,
        authorization=auth,
    )


def _owned(tmp_path: Path, *, structural=(), empty=(), root_empty=None):
    ref = tmp_path / "ref"
    ref.mkdir()
    registry = TargetReservationRegistry()
    owner = registry.new_owner()
    root = ref / "tree"
    tree = _tree(ref, structural=structural, empty=empty, root_empty=root_empty)
    assert registry.reserve_subtree(str(root), owner) is True
    service = TreeStructureCreationService(SafeDirectoryCreator(), registry)
    return ref, registry, owner, tree, service


def test_creates_root_and_nested_structural_directories(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(
        tmp_path, structural=("tree/dir", "tree/dir/sub")
    )
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is True
        assert result.cleanup_complete is True
        assert result.cancelled is False
        assert [item.relative_path for item in result.directories] == [
            "tree", "tree/dir", "tree/dir/sub",
        ]
        assert (ref / "tree" / "dir" / "sub").is_dir()
        assert all(item.state.value == "CREATED" for item in result.directories)
        assert all(item.device and item.inode for item in result.directories)
    finally:
        registry.release(str(ref / "tree"), owner)


def test_creates_empty_directories_in_deterministic_order(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(
        tmp_path,
        structural=("tree/dir",),
        empty=("tree/empty-z", "tree/empty-a", "tree/dir/empty"),
    )
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is True
        paths = [item.relative_path for item in result.directories]
        assert paths == [
            "tree", "tree/dir", "tree/empty-a", "tree/empty-z",
            "tree/dir/empty",
        ]
        assert (ref / "tree" / "empty-a").is_dir()
    finally:
        registry.release(str(ref / "tree"), owner)


def test_empty_only_tree_creates_root_and_empty_directory(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(
        tmp_path, empty=("tree/empty",),
    )
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is True
        assert (ref / "tree" / "empty").is_dir()
        assert not (ref / "tree" / "dir").exists()
    finally:
        registry.release(str(ref / "tree"), owner)


def test_root_only_empty_tree_creates_root(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(tmp_path, root_empty=True)
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is True
        assert (ref / "tree").is_dir()
        assert result.directories[0].role is TreeElementRole.EMPTY_DIRECTORY
    finally:
        registry.release(str(ref / "tree"), owner)


def test_existing_terminal_directory_blocks_without_adoption(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(tmp_path)
    (ref / "tree").mkdir()
    marker = ref / "tree" / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is False
        assert result.directories[0].state.value == "BLOCKED"
        assert marker.read_text(encoding="utf-8") == "keep"
    finally:
        registry.release(str(ref / "tree"), owner)


def test_missing_ancestor_blocks(tmp_path: Path) -> None:
    ref, registry, owner, _, service = _owned(tmp_path)
    tree = _tree(ref)
    tree = _with_root(tree, "outer/tree")
    registry.release(str(ref / "tree"), owner)
    assert registry.reserve_subtree(str(ref / "outer" / "tree"), owner)
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is False
        assert result.directories[0].state.value == "BLOCKED"
    finally:
        registry.release(str(ref / "outer" / "tree"), owner)


def _with_root(tree: PlannedTreeOperation, root: str) -> PlannedTreeOperation:
    from dataclasses import replace
    auth = tree.authorization
    assert auth is not None
    return replace(
        tree,
        root_relative_path=RelativePath(root),
        elements=(_element(root, TreeElementRole.ROOT),),
        authorization=replace(
            auth,
            root_relative_path=RelativePath(root),
            authorized_structural_directories=(),
            authorized_empty_directories=(root,),
        ),
    )


def test_ancestor_file_blocks(tmp_path: Path) -> None:
    ref, registry, owner, _, service = _owned(tmp_path)
    (ref / "outer").write_text("file", encoding="utf-8")
    tree = _with_root(_tree(ref), "outer/tree")
    registry.release(str(ref / "tree"), owner)
    assert registry.reserve_subtree(str(ref / "outer" / "tree"), owner)
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is False
        assert result.directories[0].state.value == "BLOCKED"
    finally:
        registry.release(str(ref / "outer" / "tree"), owner)


def test_symlink_root_and_ancestor_block(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(tmp_path)
    (ref / "tree").symlink_to(tmp_path / "outside", target_is_directory=True)
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is False
        assert result.directories[0].state.value == "BLOCKED"
    finally:
        registry.release(str(ref / "tree"), owner)

    (tmp_path / "second").mkdir()
    ref2, registry2, owner2, _, service2 = _owned(tmp_path / "second")
    (ref2 / "outer").symlink_to(tmp_path / "outside", target_is_directory=True)
    tree2 = _with_root(_tree(ref2), "outer/tree")
    registry2.release(str(ref2 / "tree"), owner2)
    assert registry2.reserve_subtree(str(ref2 / "outer" / "tree"), owner2)
    try:
        result = service2.create_structure(tree2, owner2)
        assert result.completed is False
        assert result.directories[0].state.value == "BLOCKED"
    finally:
        registry2.release(str(ref2 / "outer" / "tree"), owner2)


def test_ownership_absent_or_wrong_is_blocked(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(tmp_path, structural=("tree/dir",))
    wrong = registry.new_owner()
    try:
        no_owner = service.create_structure(tree, ReservationOwner("forged"))
        assert no_owner.completed is False
        assert no_owner.directories[0].state.value == "NOT_EXECUTED"
        wrong_result = service.create_structure(tree, wrong)
        assert wrong_result.completed is False
        assert wrong_result.directories[0].state.value == "NOT_EXECUTED"
        valid = service.create_structure(tree, owner)
        assert valid.completed is True
    finally:
        registry.release(str(ref / "tree"), owner)


def test_failure_after_some_directories_cleans_only_created_empty_dirs(
    tmp_path: Path,
) -> None:
    ref, registry, owner, tree, service = _owned(
        tmp_path, structural=("tree/dir", "tree/dir/sub")
    )

    class FailingCreator:
        def __init__(self) -> None:
            self.base = SafeDirectoryCreator()
            self.calls = 0

        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            self.calls += 1
            if self.calls == 2:
                raise DirectoryCreationError(
                    DirectoryPreparation(str(root), path, "", {}),
                    "simulated failure",
                    code="FAILED",
                )
            return self.base.prepare_directory(root, path)

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return self.base.cleanup(preparation, in_use=in_use)

    service = TreeStructureCreationService(FailingCreator(), registry)
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is False
        assert result.cleanup_complete is True
        assert not (ref / "tree").exists()
    finally:
        registry.release(str(ref / "tree"), owner)


def test_cleanup_does_not_remove_preexisting_or_nonempty_directories(
    tmp_path: Path,
) -> None:
    ref, registry, owner, tree, service = _owned(tmp_path, structural=("tree/dir",))
    marker = ref / "tree" / "external.txt"
    original = SafeDirectoryCreator()

    class AddExternalAfterRoot:
        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            result = original.prepare_directory(
                root, path, expected_identities=expected_identities
            )
            if path == "tree":
                marker.write_text("external", encoding="utf-8")
                return result
            raise DirectoryCreationError(
                DirectoryPreparation(str(root), path, "", {}),
                "simulated failure after root",
                code="FAILED",
            )

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return original.cleanup(preparation, in_use=in_use)

    service = TreeStructureCreationService(AddExternalAfterRoot(), registry)
    try:
        result = service.create_structure(tree, owner)
        assert result.completed is False
        assert (ref / "tree").is_dir()
        assert marker.read_text(encoding="utf-8") == "external"
        assert result.cleanup_complete is False
    finally:
        registry.release(str(ref / "tree"), owner)


def test_concurrent_incompatible_reservation_blocks(tmp_path: Path) -> None:
    ref, registry, owner, tree, service = _owned(tmp_path)
    other = registry.new_owner()
    assert registry.reserve_subtree(str(tmp_path / "somewhere-else"), other)
    try:
        result = service.create_structure(tree, other)
        assert result.completed is False
        assert result.directories[0].state.value == "NOT_EXECUTED"
    finally:
        registry.release(str(tmp_path / "somewhere-else"), other)
        registry.release(str(ref / "tree"), owner)


def test_terminal_creator_rejects_absolute_traversal_and_existing(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    creator = SafeDirectoryCreator()
    with pytest.raises(DirectoryCreationError) as absolute:
        creator.prepare_directory(str(root), "/absolute")
    assert absolute.value.code == "INVALID_PATH"
    with pytest.raises(DirectoryCreationError) as traversal:
        creator.prepare_directory(str(root), "a/../outside")
    assert traversal.value.code == "INVALID_PATH"
    (root / "exists").mkdir()
    with pytest.raises(DirectoryCreationError) as exists:
        creator.prepare_directory(str(root), "exists")
    assert exists.value.code == "EXISTS"


def test_directory_identity_change_is_detected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    parent = root / "tree"
    parent.mkdir()
    old = parent.stat()
    parent.rmdir()
    parent.mkdir()
    creator = SafeDirectoryCreator()
    with pytest.raises(DirectoryCreationError) as raised:
        creator.prepare_directory(
            str(root), "tree/child",
            expected_identities={"tree": (old.st_dev, old.st_ino)},
        )
    assert raised.value.code == "IDENTITY_CHANGED"


def test_creation_race_blocks_without_adoption(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    root.mkdir()
    creator = SafeDirectoryCreator()
    original_mkdir = os.mkdir

    def racing_mkdir(name, mode=0o777, *, dir_fd=None):
        original_mkdir(name, mode, dir_fd=dir_fd)
        original_mkdir(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(
        "gipler_engine.infrastructure.publishing.directory_creator.os.mkdir",
        racing_mkdir,
    )
    with pytest.raises(DirectoryCreationError) as raised:
        creator.prepare_directory(str(root), "tree")
    assert raised.value.code == "EXISTS"
