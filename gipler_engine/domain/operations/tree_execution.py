"""Contracts and pure aggregation for future tree execution results."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum

from ..inventory.entries import EntryKind
from .execution import OperationExecutionResult, OperationExecutionState
from .plan import OperationKind
from .tree import PlannedTreeOperation, TreeElementRole, TreeEligibility


class TreeDirectoryState(StrEnum):
    CREATED = "CREATED"
    REUSED = "REUSED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    NOT_EXECUTED = "NOT_EXECUTED"


@dataclass(frozen=True, slots=True)
class TreeDirectoryResult:
    """Result of one structural/empty directory.

    The selected tree ROOT is not exposed as a separate directory-result role:
    it is represented as STRUCTURAL_DIRECTORY when it contains eligible
    descendants, or as EMPTY_DIRECTORY when the whole tree is empty. FILE,
    ROOT, DIRECTORY, SYMLINK and OTHER are invalid here.
    """

    relative_path: str
    role: TreeElementRole
    state: TreeDirectoryState
    device: int = 0
    inode: int = 0
    detail: str = ""

    def __post_init__(self) -> None:
        if self.role not in {
            TreeElementRole.STRUCTURAL_DIRECTORY,
            TreeElementRole.EMPTY_DIRECTORY,
        }:
            raise ValueError(
                "tree directory result role must be STRUCTURAL_DIRECTORY "
                "or EMPTY_DIRECTORY"
            )


@dataclass(frozen=True, slots=True)
class TreeStructureCreationResult:
    """Result of creating only the directory structure of a tree."""

    tree_id: str
    authorization_id: str
    manifest_digest: str
    directories: tuple[TreeDirectoryResult, ...] = ()
    completed: bool = False
    cancelled: bool = False
    cleanup_complete: bool = True
    blockers: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()

    @property
    def created_directories(self) -> tuple[str, ...]:
        return tuple(
            item.relative_path for item in self.directories
            if item.state is TreeDirectoryState.CREATED
        )


@dataclass(frozen=True, slots=True)
class TreeExecutionResult:
    tree_id: str
    authorization_id: str
    manifest_digest: str
    tree_intent_id: str = ""
    state: OperationExecutionState = OperationExecutionState.PENDING
    file_results: tuple[OperationExecutionResult, ...] = field(default_factory=tuple)
    directory_results: tuple[TreeDirectoryResult, ...] = field(default_factory=tuple)
    published_files: tuple[str, ...] = ()
    deleted_files: tuple[str, ...] = ()
    created_directories: tuple[str, ...] = ()
    blocked_elements: tuple[str, ...] = ()
    failed_elements: tuple[str, ...] = ()
    not_executed_elements: tuple[str, ...] = ()
    partial_manifest: bool = False
    cancellation_requested: bool = False
    structure_cleanup_complete: bool = False
    verification_satisfied: bool = True
    reconciliation_required: bool = False
    reconciliation_recorded: bool = False
    reasons: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()

    @property
    def cancelled(self) -> bool:
        return self.state is OperationExecutionState.CANCELLED

    @property
    def cancelled_before_publication(self) -> bool:
        return (
            self.cancellation_requested
            and self.state is OperationExecutionState.CANCELLED
            and not self.published_files
        )

    @property
    def has_physical_effects(self) -> bool:
        return bool(
            self.published_files
            or (self.created_directories and not self.structure_cleanup_complete)
        )


def aggregate_tree_execution(
    tree: PlannedTreeOperation,
    *,
    file_results: Iterable[OperationExecutionResult] = (),
    directory_results: Iterable[TreeDirectoryResult] = (),
    tree_intent_id: str = "",
    cancellation_requested: bool = False,
    structure_cleanup_complete: bool = False,
    verification_satisfied: bool = True,
    reconciliation_required: bool = False,
    reconciliation_recorded: bool = False,
    reasons: Iterable[str] = (),
    blockers: Iterable[str] = (),
    uncertainties: Iterable[str] = (),
    stale_reasons: Iterable[str] = (),
) -> TreeExecutionResult:
    """Aggregate already-collected results without side effects.

    This function is intentionally pure: it does not inspect the filesystem,
    journal, authorization store or any service.
    """
    files = tuple(file_results)
    directories = tuple(directory_results)
    reason_list = list(reasons)
    blocker_list = list(blockers)
    uncertainty_list = list(uncertainties)
    stale_list = list(stale_reasons)
    reason_list.extend(stale_list)
    reconciliation = bool(reconciliation_required)

    authorized_files = tuple(
        operation.relative_path.value for operation in tree.file_operations
    )
    operations_by_path = {
        operation.relative_path.value: operation
        for operation in tree.file_operations
    }
    empty_paths = {
        item.relative_path.value for item in tree.eligible_empty_directories
    }
    expected_directories = {
        element.relative_path.value: _directory_result_role(element, empty_paths)
        for element in tree.elements
        if element.eligibility is TreeEligibility.ELIGIBLE
        and element.kind is EntryKind.DIRECTORY
        and element.role in {
            TreeElementRole.ROOT,
            TreeElementRole.STRUCTURAL_DIRECTORY,
            TreeElementRole.EMPTY_DIRECTORY,
        }
    }

    file_by_path: dict[str, OperationExecutionResult] = {}
    directory_by_path: dict[str, TreeDirectoryResult] = {}
    contradictory = False
    for result in files:
        path = str(result.relative_path)
        if path in file_by_path:
            contradictory = True
            reason_list.append(f"duplicate file result: {path}")
        file_by_path[path] = result
    for result in directories:
        path = str(result.relative_path)
        if path in directory_by_path:
            contradictory = True
            reason_list.append(f"duplicate directory result: {path}")
        directory_by_path[path] = result

    for path in sorted(set(file_by_path) - set(authorized_files)):
        contradictory = True
        reason_list.append(f"unexpected file result: {path}")
    for path in sorted(set(directory_by_path) - set(expected_directories)):
        contradictory = True
        reason_list.append(f"unexpected directory result: {path}")

    published_files: set[str] = set()
    deleted_files: set[str] = set()
    created_directories: set[str] = set()
    blocked: set[str] = set()
    failed: set[str] = set()
    not_executed: set[str] = set()

    for path in authorized_files:
        result = file_by_path.get(path)
        if result is None:
            not_executed.add(path)
            continue
        operation = operations_by_path[path]
        is_delete = operation.kind is OperationKind.DELETE
        if result.published:
            published_files.add(path)
        if is_delete and result.deleted:
            deleted_files.add(path)
        if result.reconciliation_required:
            reconciliation = True
        if result.state is OperationExecutionState.SUCCEEDED:
            if is_delete:
                if not result.deleted:
                    contradictory = True
                    reason_list.append(
                        f"delete reported success without deletion: {path}"
                    )
            elif not result.published:
                contradictory = True
                reason_list.append(f"file reported success without publication: {path}")
        elif result.state is OperationExecutionState.RECONCILIATION_REQUIRED:
            reconciliation = True
            failed.add(path)
        elif result.state is OperationExecutionState.BLOCKED:
            blocked.add(path)
        elif result.state is OperationExecutionState.CANCELLED:
            not_executed.add(path)
        else:
            failed.add(path)
        if (result.published or result.deleted) and result.state in {
            OperationExecutionState.BLOCKED,
            OperationExecutionState.CANCELLED,
            OperationExecutionState.FAILED,
            OperationExecutionState.STALE,
            OperationExecutionState.PENDING,
            OperationExecutionState.AUTHORIZED,
            OperationExecutionState.STARTED,
        }:
            contradictory = True
            reconciliation = True
            reason_list.append(
                f"file result is contradictory: {path} state={result.state.value}"
            )

    for path, expected_role in expected_directories.items():
        result = directory_by_path.get(path)
        if result is None:
            not_executed.add(path)
            continue
        if result.role is not expected_role:
            contradictory = True
            reason_list.append(f"directory role changed in result: {path}")
        if result.state is TreeDirectoryState.CREATED:
            created_directories.add(path)
        elif result.state is TreeDirectoryState.REUSED:
            pass
        elif result.state is TreeDirectoryState.BLOCKED:
            blocked.add(path)
        elif result.state is TreeDirectoryState.FAILED:
            failed.add(path)
        elif result.state is TreeDirectoryState.NOT_EXECUTED:
            not_executed.add(path)

    if not expected_directories and not authorized_files:
        contradictory = True
        reason_list.append("tree result has no authorized elements")

    if contradictory and not reconciliation:
        reconciliation = True

    all_files_complete = bool(authorized_files) and all(
        path in file_by_path
        and file_by_path[path].state is OperationExecutionState.SUCCEEDED
        and (
            file_by_path[path].deleted
            if operations_by_path[path].kind is OperationKind.DELETE
            else file_by_path[path].published
        )
        for path in authorized_files
    )
    if not authorized_files:
        all_files_complete = True
    all_directories_complete = all(
        path in directory_by_path
        and directory_by_path[path].state in {
            TreeDirectoryState.CREATED, TreeDirectoryState.REUSED,
        }
        for path in expected_directories
    )
    all_complete = (
        all_files_complete
        and all_directories_complete
        and not blocked
        and not failed
        and not not_executed
        and not reconciliation
        and not contradictory
        and verification_satisfied
        and not blocker_list
        and not uncertainty_list
        and not stale_list
    )

    residual_structure = (
        bool(created_directories)
        and not published_files
        and not structure_cleanup_complete
        and not all_complete
    )
    if residual_structure:
        reconciliation = True
    physical_effects = (
        bool(published_files) or bool(deleted_files) or bool(residual_structure)
    )

    if all_complete:
        state = OperationExecutionState.SUCCEEDED
    elif reconciliation:
        state = OperationExecutionState.RECONCILIATION_REQUIRED
    elif cancellation_requested and not physical_effects:
        state = OperationExecutionState.CANCELLED
    elif physical_effects:
        state = OperationExecutionState.PARTIAL
    elif stale_list or any(
        result.state is OperationExecutionState.STALE for result in files
    ):
        state = OperationExecutionState.STALE
    elif blocker_list or blocked:
        state = OperationExecutionState.BLOCKED
    elif uncertainty_list:
        state = OperationExecutionState.PARTIAL
    else:
        state = OperationExecutionState.FAILED

    if state is OperationExecutionState.SUCCEEDED:
        blockers = ()
        uncertainties = ()
    manifest_blocked = {
        element.relative_path.value for element in tree.elements
        if element.eligibility is TreeEligibility.BLOCKED
    }
    result = TreeExecutionResult(
        tree_id=tree.tree_id,
        authorization_id=(
            tree.authorization.authorization_id
            if tree.authorization is not None else ""
        ),
        manifest_digest=tree.manifest_digest,
        tree_intent_id=tree_intent_id,
        state=state,
        file_results=files,
        directory_results=directories,
        published_files=tuple(sorted(published_files)),
        deleted_files=tuple(sorted(deleted_files)),
        created_directories=tuple(sorted(created_directories)),
        blocked_elements=tuple(sorted(blocked | manifest_blocked)),
        failed_elements=tuple(sorted(failed)),
        not_executed_elements=tuple(sorted(not_executed)),
        partial_manifest=tree.blocked_count > 0,
        cancellation_requested=cancellation_requested,
        structure_cleanup_complete=structure_cleanup_complete,
        verification_satisfied=verification_satisfied,
        reconciliation_required=reconciliation,
        reconciliation_recorded=reconciliation_recorded,
        reasons=tuple(dict.fromkeys(reason_list)),
        blockers=tuple(dict.fromkeys(blocker_list)),
        uncertainties=tuple(dict.fromkeys(uncertainty_list)),
    )
    return result


def _directory_result_role(element, empty_paths: set[str]) -> TreeElementRole:
    if element.relative_path.value in empty_paths:
        return TreeElementRole.EMPTY_DIRECTORY
    return TreeElementRole.STRUCTURAL_DIRECTORY
