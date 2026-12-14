"""Pure aggregation tests for future tree execution results."""
from __future__ import annotations

from dataclasses import replace

import pytest

from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.operations.execution import (
    OperationExecutionResult,
    OperationExecutionState,
)
from gipler_engine.domain.operations.plan import (
    OperationDirection,
    OperationKind,
    PlannedOperation,
)
from gipler_engine.domain.operations.preconditions import OperationPrecondition
from gipler_engine.domain.operations.tree import (
    PlannedTreeOperation,
    TreeAuthorization,
    TreeElement,
    TreeElementRole,
    TreeEligibility,
)
from gipler_engine.domain.operations.tree_execution import (
    TreeDirectoryResult,
    TreeDirectoryState,
    aggregate_tree_execution,
)
from gipler_engine.domain.shared.ids import (
    AnalysisId,
    OperationId,
    ReferenceId,
    RootId,
    WorkspaceId,
)
from gipler_engine.domain.shared.paths import RelativePath


def _element(
    path: str,
    role: TreeElementRole,
    *,
    kind: EntryKind = EntryKind.DIRECTORY,
    eligibility: TreeEligibility = TreeEligibility.ELIGIBLE,
    operation_id: str | None = None,
) -> TreeElement:
    return TreeElement(
        relative_path=RelativePath(path),
        kind=kind,
        role=role,
        eligibility=eligibility,
        operation_id=OperationId(operation_id) if operation_id else None,
    )


def _operation(path: str) -> PlannedOperation:
    return PlannedOperation(
        operation_id=OperationId(f"op-{path.replace('/', '-')}"),
        kind=OperationKind.COPY_NEW,
        relative_path=RelativePath(path),
        source_root_id=RootId("master"),
        destination_root_id=RootId("ref-1"),
        precondition=OperationPrecondition(
            source_kind="FILE",
            source_hash=f"hash:{path}",
            create_parent_directories=True,
        ),
        parent_directories=(),
    )


def _tree(*, partial: bool = False, empty_only: bool = False) -> PlannedTreeOperation:
    if empty_only:
        elements = (
            _element("tree", TreeElementRole.ROOT),
            _element("tree/empty", TreeElementRole.EMPTY_DIRECTORY),
        )
        file_operations = ()
    else:
        elements = [
            _element("tree", TreeElementRole.ROOT),
            _element("tree/dir", TreeElementRole.STRUCTURAL_DIRECTORY),
            _element("tree/empty", TreeElementRole.EMPTY_DIRECTORY),
            _element(
                "tree/dir/a.txt", TreeElementRole.FILE, kind=EntryKind.FILE,
                operation_id="op-tree-dir-a",
            ),
            _element(
                "tree/b.txt", TreeElementRole.FILE, kind=EntryKind.FILE,
                operation_id="op-tree-b",
            ),
        ]
        file_operations = (
            _operation("tree/dir/a.txt"),
            _operation("tree/b.txt"),
        )
        if partial:
            elements.append(_element(
                "tree/dir/blocked.txt", TreeElementRole.FILE,
                kind=EntryKind.FILE, eligibility=TreeEligibility.BLOCKED,
            ))
        elements = tuple(elements)
    authorization = TreeAuthorization(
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
        destination_root_path="/ref",
        master_capture_id="cap-master",
        reference_capture_id="cap-ref",
        rules_revision_id="rules-1",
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
        destination_root_path="/ref",
        master_capture_id="cap-master",
        reference_capture_id="cap-ref",
        rules_revision_id="rules-1",
        elements=elements,
        file_operations=file_operations,
        manifest_digest="digest-1",
        authorization=authorization,
    )


def _file_result(
    path: str,
    state: OperationExecutionState = OperationExecutionState.SUCCEEDED,
    *,
    published: bool | None = None,
) -> OperationExecutionResult:
    return OperationExecutionResult(
        operation_id=OperationId(f"op-{path.replace('/', '-')}"),
        operation_kind="COPY_NEW",
        relative_path=path,
        state=state,
        published=state is OperationExecutionState.SUCCEEDED
        if published is None else published,
        reconciliation_required=(
            state is OperationExecutionState.RECONCILIATION_REQUIRED
        ),
    )


def _dir_result(
    path: str,
    role: TreeElementRole,
    state: TreeDirectoryState = TreeDirectoryState.CREATED,
) -> TreeDirectoryResult:
    return TreeDirectoryResult(
        relative_path=path,
        role=role,
        state=state,
        device=1,
        inode=1,
    )


def _directory_results(
    tree: PlannedTreeOperation,
    *,
    state: TreeDirectoryState = TreeDirectoryState.CREATED,
) -> tuple[TreeDirectoryResult, ...]:
    empty = {item.relative_path.value for item in tree.eligible_empty_directories}
    result = []
    for item in tree.elements:
        if item.kind is not EntryKind.DIRECTORY:
            continue
        if item.eligibility is not TreeEligibility.ELIGIBLE:
            continue
        if item.role not in {
            TreeElementRole.ROOT,
            TreeElementRole.STRUCTURAL_DIRECTORY,
            TreeElementRole.EMPTY_DIRECTORY,
        }:
            continue
        role = (
            TreeElementRole.EMPTY_DIRECTORY
            if item.relative_path.value in empty
            else TreeElementRole.STRUCTURAL_DIRECTORY
        )
        result.append(_dir_result(item.relative_path.value, role, state))
    return tuple(result)


def _all_success(tree: PlannedTreeOperation):
    files = tuple(_file_result(op.relative_path.value) for op in tree.file_operations)
    return files, _directory_results(tree)


def test_fully_executed_tree_succeeds() -> None:
    tree = _tree()
    files, directories = _all_success(tree)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state is OperationExecutionState.SUCCEEDED
    assert result.published_files == ("tree/b.txt", "tree/dir/a.txt")
    assert result.created_directories == (
        "tree", "tree/dir", "tree/empty",
    )
    assert result.blocked_elements == ()
    assert result.failed_elements == ()
    assert result.not_executed_elements == ()
    assert result.partial_manifest is False
    assert result.reconciliation_required is False


def test_partial_manifest_subset_can_succeed() -> None:
    tree = _tree(partial=True)
    files, directories = _all_success(tree)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state is OperationExecutionState.SUCCEEDED
    assert result.partial_manifest is True
    assert result.blocked_elements == ("tree/dir/blocked.txt",)
    assert "tree/dir/blocked.txt" not in result.published_files


def test_failure_before_any_effect_is_failed() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt", OperationExecutionState.FAILED),
        _file_result("tree/b.txt", OperationExecutionState.FAILED),
    )
    directories = _directory_results(tree, state=TreeDirectoryState.NOT_EXECUTED)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state is OperationExecutionState.FAILED
    assert not result.published_files
    assert result.failed_elements
    assert result.not_executed_elements
    assert not result.has_physical_effects


def test_failure_after_creating_structure_without_cleanup_requires_reconciliation() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt", OperationExecutionState.FAILED),
        _file_result("tree/b.txt", OperationExecutionState.FAILED),
    )
    directories = _directory_results(tree)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
    assert result.reconciliation_required is True
    assert result.created_directories


def test_failure_after_creating_structure_with_cleanup_can_be_failed() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt", OperationExecutionState.FAILED),
        _file_result("tree/b.txt", OperationExecutionState.FAILED),
    )
    directories = _directory_results(tree)
    result = aggregate_tree_execution(
        tree,
        file_results=files,
        directory_results=directories,
        structure_cleanup_complete=True,
    )
    assert result.state is OperationExecutionState.FAILED
    assert result.reconciliation_required is False
    assert result.has_physical_effects is False


def test_failure_after_publishing_files_is_partial() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt"),
        _file_result("tree/b.txt", OperationExecutionState.FAILED),
    )
    directories = _directory_results(tree)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state is OperationExecutionState.PARTIAL
    assert result.published_files == ("tree/dir/a.txt",)
    assert "tree/b.txt" in result.failed_elements
    assert result.has_physical_effects is True


def test_cancellation_without_effects_is_cancelled() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt", OperationExecutionState.CANCELLED),
        _file_result("tree/b.txt", OperationExecutionState.CANCELLED),
    )
    directories = _directory_results(tree, state=TreeDirectoryState.NOT_EXECUTED)
    result = aggregate_tree_execution(
        tree,
        file_results=files,
        directory_results=directories,
        cancellation_requested=True,
    )
    assert result.state is OperationExecutionState.CANCELLED
    assert result.cancelled is True
    assert result.cancelled_before_publication is True
    assert result.has_physical_effects is False


def test_cancellation_after_structure_cleanup_is_cancelled() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt", OperationExecutionState.CANCELLED),
        _file_result("tree/b.txt", OperationExecutionState.CANCELLED),
    )
    directories = _directory_results(tree)
    result = aggregate_tree_execution(
        tree,
        file_results=files,
        directory_results=directories,
        cancellation_requested=True,
        structure_cleanup_complete=True,
    )
    assert result.state is OperationExecutionState.CANCELLED
    assert result.has_physical_effects is False


def test_cancellation_with_residual_structure_requires_reconciliation() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt", OperationExecutionState.CANCELLED),
        _file_result("tree/b.txt", OperationExecutionState.CANCELLED),
    )
    directories = _directory_results(tree)
    result = aggregate_tree_execution(
        tree,
        file_results=files,
        directory_results=directories,
        cancellation_requested=True,
    )
    assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
    assert result.reconciliation_required is True
    assert result.created_directories


def test_cancellation_after_publication_is_never_cancelled() -> None:
    tree = _tree()
    files = (
        _file_result("tree/dir/a.txt"),
        _file_result("tree/b.txt", OperationExecutionState.CANCELLED),
    )
    directories = _directory_results(tree)
    result = aggregate_tree_execution(
        tree,
        file_results=files,
        directory_results=directories,
        cancellation_requested=True,
    )
    assert result.state is OperationExecutionState.PARTIAL
    assert result.state is not OperationExecutionState.CANCELLED
    assert result.published_files == ("tree/dir/a.txt",)


def test_reconciliation_is_preserved() -> None:
    tree = _tree()
    files, directories = _all_success(tree)
    result = aggregate_tree_execution(
        tree,
        file_results=files,
        directory_results=directories,
        reconciliation_required=True,
        reconciliation_recorded=True,
    )
    assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
    assert result.reconciliation_required is True
    assert result.reconciliation_recorded is True


def test_empty_only_tree_succeeds() -> None:
    tree = _tree(empty_only=True)
    files, directories = _all_success(tree)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state is OperationExecutionState.SUCCEEDED
    assert result.published_files == ()
    assert result.created_directories == ("tree", "tree/empty")
    assert result.created_directories


def test_authorized_elements_not_executed_are_reported() -> None:
    tree = _tree()
    files = (_file_result("tree/dir/a.txt"),)
    directories = _directory_results(tree)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state is OperationExecutionState.PARTIAL
    assert "tree/b.txt" in result.not_executed_elements
    assert "tree/b.txt" not in result.published_files


def test_contradictory_results_never_succeed_or_cancel() -> None:
    tree = _tree()
    # Success without publication is contradictory.
    files = (
        _file_result("tree/dir/a.txt", published=False),
        _file_result("tree/b.txt"),
    )
    directories = _directory_results(tree)
    result = aggregate_tree_execution(tree, file_results=files, directory_results=directories)
    assert result.state not in {
        OperationExecutionState.SUCCEEDED,
        OperationExecutionState.CANCELLED,
    }
    assert result.reconciliation_required is True
    assert result.reasons

    # Publication with a cancelled state is contradictory and must not be cancelled.
    bad = (
        _file_result(
            "tree/dir/a.txt", OperationExecutionState.CANCELLED, published=True
        ),
        _file_result("tree/b.txt", OperationExecutionState.CANCELLED),
    )
    result = aggregate_tree_execution(
        tree,
        file_results=bad,
        directory_results=directories,
        cancellation_requested=True,
    )
    assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
    assert result.state is not OperationExecutionState.CANCELLED
    assert result.published_files == ("tree/dir/a.txt",)


def test_blocked_and_stale_without_effects_are_not_failed_generic() -> None:
    tree = _tree()
    directories = _directory_results(tree, state=TreeDirectoryState.NOT_EXECUTED)
    blocked = aggregate_tree_execution(
        tree,
        directory_results=directories,
        blockers=("destination unsafe",),
    )
    assert blocked.state is OperationExecutionState.BLOCKED
    stale = aggregate_tree_execution(
        tree,
        directory_results=directories,
        stale_reasons=("membership changed",),
    )
    assert stale.state is OperationExecutionState.STALE


def test_root_is_projected_to_structural_or_empty_directory_result() -> None:
    with pytest.raises(ValueError):
        TreeDirectoryResult(
            relative_path="tree",
            role=TreeElementRole.ROOT,
            state=TreeDirectoryState.CREATED,
        )

    tree = _tree(empty_only=True)
    files, directories = _all_success(tree)
    assert {result.relative_path: result.role for result in directories}[
        "tree"
    ] is TreeElementRole.STRUCTURAL_DIRECTORY
    result = aggregate_tree_execution(
        tree, file_results=files, directory_results=directories
    )
    assert result.state is OperationExecutionState.SUCCEEDED

    root_only = replace(
        _tree(empty_only=True),
        elements=(_element("tree", TreeElementRole.ROOT),),
    )
    empty_root = TreeDirectoryResult(
        relative_path="tree",
        role=TreeElementRole.EMPTY_DIRECTORY,
        state=TreeDirectoryState.CREATED,
    )
    result = aggregate_tree_execution(
        root_only,
        file_results=(),
        directory_results=(empty_root,),
    )
    assert result.state is OperationExecutionState.SUCCEEDED
