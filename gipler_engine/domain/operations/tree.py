"""Domain model for a planned operation over a directory tree."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum

from ..inventory.entries import EntryKind
from ..shared.ids import AnalysisId, OperationId, ReferenceId, RootId, WorkspaceId
from ..shared.paths import RelativePath
from .plan import OperationDirection, PlanState, PlannedOperation


class TreeElementRole(StrEnum):
    ROOT = "ROOT"
    STRUCTURAL_DIRECTORY = "STRUCTURAL_DIRECTORY"
    EMPTY_DIRECTORY = "EMPTY_DIRECTORY"
    FILE = "FILE"
    DIRECTORY = "DIRECTORY"
    SYMLINK = "SYMLINK"
    OTHER = "OTHER"


class TreeEligibility(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    DELETABLE = "DELETABLE"
    NO_OPERATION = "NO_OPERATION"
    EXCLUDED = "EXCLUDED"
    INDETERMINATE = "INDETERMINATE"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class TreeElement:
    relative_path: RelativePath
    kind: EntryKind
    role: TreeElementRole
    eligibility: TreeEligibility
    reason: str = ""
    source_kind: str = ""
    source_hash: str = ""
    source_observation: str = ""
    source_device: int = 0
    source_inode: int = 0
    destination_absent: bool = True
    destination_device: int = 0
    destination_inode: int = 0
    destination_hash: str = ""
    destination_size: int = 0
    reused: bool = False
    operation_kind: str = ""
    comparison_outcome: str = ""
    operation_id: OperationId | None = None

    def canonical(self) -> dict:
        return {
            "relative_path": self.relative_path.value,
            "kind": self.kind.value,
            "role": self.role.value,
            "eligibility": self.eligibility.value,
            "reason": self.reason,
            "source_kind": self.source_kind,
            "source_hash": self.source_hash,
            "source_observation": self.source_observation,
            "source_device": int(self.source_device),
            "source_inode": int(self.source_inode),
            "destination_absent": bool(self.destination_absent),
            "destination_device": int(self.destination_device),
            "destination_inode": int(self.destination_inode),
            "destination_hash": self.destination_hash,
            "destination_size": int(self.destination_size),
            "reused": bool(self.reused),
            "operation_kind": self.operation_kind,
            "comparison_outcome": self.comparison_outcome,
        }


@dataclass(frozen=True, slots=True)
class TreeAuthorization:
    authorization_id: str
    tree_id: str
    manifest_digest: str
    workspace_id: WorkspaceId
    reference_id: ReferenceId
    analysis_id: AnalysisId
    direction: OperationDirection
    root_relative_path: RelativePath
    source_root_id: RootId
    destination_root_id: RootId
    source_root_path: str
    destination_root_path: str
    master_capture_id: str
    reference_capture_id: str
    rules_revision_id: str
    authorized_element_paths: tuple[str, ...] = ()
    authorized_file_operation_ids: tuple[OperationId, ...] = ()
    authorized_structural_directories: tuple[str, ...] = ()
    authorized_empty_directories: tuple[str, ...] = ()
    selected_element_paths: tuple[str, ...] = ()
    created_at: str = ""


@dataclass(frozen=True, slots=True)
class PlannedTreeOperation:
    tree_id: str
    workspace_id: WorkspaceId
    reference_id: ReferenceId
    analysis_id: AnalysisId
    direction: OperationDirection
    root_relative_path: RelativePath
    source_root_id: RootId
    destination_root_id: RootId
    source_root_path: str
    destination_root_path: str
    master_capture_id: str
    reference_capture_id: str
    rules_revision_id: str
    elements: tuple[TreeElement, ...] = ()
    file_operations: tuple[PlannedOperation, ...] = field(default_factory=tuple)
    manifest_digest: str = ""
    allow_existing_root: bool = False
    blockers: tuple[str, ...] = ()
    state: PlanState = PlanState.DRAFT
    authorization: TreeAuthorization | None = None

    @property
    def manifest_revision(self) -> str:
        return self.manifest_digest

    @property
    def file_operation_ids(self) -> tuple[OperationId, ...]:
        return tuple(item.operation_id for item in self.file_operations)

    @property
    def eligible_files(self) -> tuple[TreeElement, ...]:
        return tuple(
            item for item in self.elements
            if item.role is TreeElementRole.FILE
            and item.eligibility is TreeEligibility.ELIGIBLE
        )

    @property
    def eligible_empty_directories(self) -> tuple[TreeElement, ...]:
        eligible_paths = {
            item.relative_path.value
            for item in self.elements
            if item.eligibility is TreeEligibility.ELIGIBLE
            and item.relative_path.value != self.root_relative_path.value
        }
        return tuple(
            item for item in self.elements
            if item.kind is EntryKind.DIRECTORY
            and item.eligibility is TreeEligibility.ELIGIBLE
            and item.role in (
                TreeElementRole.ROOT,
                TreeElementRole.EMPTY_DIRECTORY,
            )
            and not any(
                path.startswith(item.relative_path.value + "/")
                for path in eligible_paths
            )
        )

    @property
    def file_count(self) -> int:
        return len(self.eligible_files)

    @property
    def structural_directory_count(self) -> int:
        return sum(
            item.role is TreeElementRole.STRUCTURAL_DIRECTORY
            and item.eligibility is TreeEligibility.ELIGIBLE
            for item in self.elements
        )

    @property
    def empty_directory_count(self) -> int:
        return len(self.eligible_empty_directories)

    @property
    def deletable_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.DELETABLE
            and item.role is TreeElementRole.FILE
            for item in self.elements
        )

    @property
    def update_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.ELIGIBLE
            and item.role is TreeElementRole.FILE
            and item.operation_kind == "REPLACE_MODIFIED"
            for item in self.elements
        )

    @property
    def unchanged_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.NO_OPERATION
            for item in self.elements
        )

    @property
    def excluded_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.EXCLUDED
            for item in self.elements
        )

    @property
    def indeterminate_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.INDETERMINATE
            for item in self.elements
        )

    @property
    def blocked_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.BLOCKED
            for item in self.elements
        )

    @property
    def new_directory_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.ELIGIBLE
            and item.kind is EntryKind.DIRECTORY
            and not item.reused
            for item in self.elements
        )

    @property
    def reused_directory_count(self) -> int:
        return sum(
            item.eligibility is TreeEligibility.ELIGIBLE
            and item.kind is EntryKind.DIRECTORY
            and item.reused
            for item in self.elements
        )

    @property
    def executable(self) -> bool:
        return (
            not self.blockers
            and (
                self.file_count > 0
                or self.deletable_count > 0
                or self.new_directory_count > 0
            )
        )

    def canonical_manifest(self) -> dict:
        return {
            "workspace_id": str(self.workspace_id),
            "reference_id": str(self.reference_id),
            "direction": self.direction.value,
            "root_relative_path": self.root_relative_path.value,
            "source_root_id": str(self.source_root_id),
            "destination_root_id": str(self.destination_root_id),
            "source_root_path": self.source_root_path,
            "destination_root_path": self.destination_root_path,
            "analysis_id": str(self.analysis_id),
            "master_capture_id": self.master_capture_id,
            "reference_capture_id": self.reference_capture_id,
            "rules_revision_id": self.rules_revision_id,
            "allow_existing_root": bool(self.allow_existing_root),
            "elements": [
                item.canonical()
                for item in self.elements
            ],
        }

    def stale(self, reason: str = "") -> "PlannedTreeOperation":
        blockers = self.blockers
        if reason:
            blockers = (*blockers, reason)
        return replace(
            self,
            state=PlanState.STALE,
            blockers=blockers,
            authorization=None,
        )

    def with_authorization(
        self, authorization: TreeAuthorization
    ) -> "PlannedTreeOperation":
        if self.state is PlanState.STALE:
            raise ValueError("stale tree plan cannot be authorized")
        return replace(
            self,
            state=PlanState.AUTHORIZED,
            authorization=authorization,
        )



@dataclass(frozen=True, slots=True)
class TreeSelection:
    """Resolved explicit selection plus structural dependencies."""

    selected_element_paths: tuple[str, ...] = ()
    authorized_element_paths: tuple[str, ...] = ()
    authorized_file_operation_ids: tuple[OperationId, ...] = ()
    authorized_structural_directories: tuple[str, ...] = ()
    authorized_empty_directories: tuple[str, ...] = ()
    dependency_paths: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def has_effect(self) -> bool:
        return bool(self.authorized_element_paths) and not self.errors


def resolve_tree_selection(
    tree: PlannedTreeOperation,
    selected_paths: tuple[str, ...] | None = None,
) -> TreeSelection:
    """Resolve a partial tree selection and its structural dependencies."""
    elements = {
        item.relative_path.value: item for item in tree.elements
    }
    if selected_paths is None:
        seed = {
            path for path, item in elements.items()
            if item.eligibility is TreeEligibility.ELIGIBLE
        }
    else:
        seed = {str(path) for path in selected_paths}
    errors: list[str] = []
    if not seed:
        errors.append("no elements selected")
    for path in sorted(seed):
        element = elements.get(path)
        if element is None:
            errors.append(f"selected element is not in the manifest: {path}")
        elif element.eligibility not in {
            TreeEligibility.ELIGIBLE, TreeEligibility.DELETABLE,
        }:
            errors.append(
                "selected element is not eligible "
                f"({element.eligibility.value}): {path}"
            )

    selected = set(seed)
    for path in sorted(seed):
        element = elements.get(path)
        if element is None or element.kind is not EntryKind.DIRECTORY:
            continue
        selected.update(
            child_path for child_path, child in elements.items()
            if child_path.startswith(path + "/")
            and child.eligibility is TreeEligibility.ELIGIBLE
        )

    effective = set(selected)
    for path in sorted(selected):
        parts = path.split("/")
        for length in range(1, len(parts)):
            ancestor = "/".join(parts[:length])
            element = elements.get(ancestor)
            if (
                element is not None
                and element.kind is EntryKind.DIRECTORY
                and element.eligibility is TreeEligibility.ELIGIBLE
            ):
                effective.add(ancestor)

    selected_paths_tuple = tuple(sorted(selected))
    effective_paths_tuple = tuple(sorted(effective))
    selected_files = tuple(
        item.operation_id for path in selected_paths_tuple
        if (item := elements.get(path)) is not None
        and item.role is TreeElementRole.FILE
        and item.eligibility in {
            TreeEligibility.ELIGIBLE, TreeEligibility.DELETABLE,
        }
        and item.operation_id is not None
    )
    authorized_structural = tuple(
        path for path in effective_paths_tuple
        if (item := elements.get(path)) is not None
        and item.kind is EntryKind.DIRECTORY
        and item.role is TreeElementRole.STRUCTURAL_DIRECTORY
        and item.eligibility is TreeEligibility.ELIGIBLE
    )
    authorized_empty = tuple(
        path for path in effective_paths_tuple
        if (item := elements.get(path)) is not None
        and item.kind is EntryKind.DIRECTORY
        and item.role is TreeElementRole.EMPTY_DIRECTORY
        and item.eligibility is TreeEligibility.ELIGIBLE
    )
    has_effect = any(
        (item := elements.get(path)) is not None
        and item.eligibility in {
            TreeEligibility.ELIGIBLE, TreeEligibility.DELETABLE,
        }
        and item.role is TreeElementRole.FILE
        for path in selected_paths_tuple
    ) or any(
        (item := elements.get(path)) is not None
        and item.eligibility is TreeEligibility.ELIGIBLE
        and item.kind is EntryKind.DIRECTORY
        and not item.reused
        for path in effective_paths_tuple
    )
    if not has_effect:
        errors.append("selection contains no executable effects")
    return TreeSelection(
        selected_element_paths=selected_paths_tuple,
        authorized_element_paths=effective_paths_tuple,
        authorized_file_operation_ids=tuple(selected_files),
        authorized_structural_directories=authorized_structural,
        authorized_empty_directories=authorized_empty,
        dependency_paths=tuple(
            path for path in effective_paths_tuple
            if path not in selected
        ),
        errors=tuple(dict.fromkeys(errors)),
    )
