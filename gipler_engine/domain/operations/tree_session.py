"""Immutable contracts for a future tree execution session and destination state."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from enum import StrEnum

from ..inventory.entries import EntryKind
from ..shared.ids import AnalysisId, OperationId, ReferenceId, RootId, WorkspaceId
from ..shared.paths import RelativePath
from .plan import OperationDirection
from .tree import TreeElementRole


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class TreeExecutionSessionStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    CANCELLING = "CANCELLING"
    CLOSED = "CLOSED"
    FAILED = "FAILED"
    PARTIAL = "PARTIAL"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"


class TreeDestinationRootState(StrEnum):
    ABSENT = "ABSENT"
    PRESENT = "PRESENT"
    UNKNOWN = "UNKNOWN"


class TreeExpectedPathState(StrEnum):
    ROOT_ABSENT = "ROOT_ABSENT"
    ROOT_PRESENT = "ROOT_PRESENT"
    ROOT_UNKNOWN = "ROOT_UNKNOWN"
    DIRECTORY = "DIRECTORY"
    FILE = "FILE"
    UNCERTAIN = "UNCERTAIN"
    ABSENT = "ABSENT"


class TreeEvidenceState(StrEnum):
    SESSION_VERIFIED = "SESSION_VERIFIED"
    JOURNAL_RECORDED = "JOURNAL_RECORDED"
    INSUFFICIENT = "INSUFFICIENT"


@dataclass(frozen=True, slots=True)
class TreePhysicalIdentity:
    device: int
    inode: int

    def __post_init__(self) -> None:
        if int(self.device) < 0 or int(self.inode) < 0:
            raise ValueError("physical identity must be non-negative")

    def canonical(self) -> dict:
        return {"device": int(self.device), "inode": int(self.inode)}


@dataclass(frozen=True, slots=True)
class TreeEvidenceReference:
    state: TreeEvidenceState
    intent_id: str = ""
    phase: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        if self.state is TreeEvidenceState.JOURNAL_RECORDED:
            if not self.intent_id or not self.phase:
                raise ValueError(
                    "journal evidence requires intent_id and phase"
                )
        if self.state is TreeEvidenceState.INSUFFICIENT and not self.detail:
            raise ValueError("insufficient evidence requires a detail")

    def canonical(self) -> dict:
        return {
            "state": self.state.value,
            "intent_id": self.intent_id,
            "phase": self.phase,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class TreeExpectedDirectory:
    relative_path: RelativePath
    role: TreeElementRole
    identity: TreePhysicalIdentity | None = None
    evidence: TreeEvidenceReference | None = None
    created_by_session: bool = True
    kind: EntryKind = EntryKind.DIRECTORY

    def __post_init__(self) -> None:
        object.__setattr__(self, "relative_path", _coerce_path(self.relative_path))
        if self.role not in {
            TreeElementRole.STRUCTURAL_DIRECTORY,
            TreeElementRole.EMPTY_DIRECTORY,
        }:
            raise ValueError(
                "expected directory role must be STRUCTURAL_DIRECTORY "
                "or EMPTY_DIRECTORY"
            )
        if self.kind is not EntryKind.DIRECTORY:
            raise ValueError("expected directory kind must be DIRECTORY")
        if not self.created_by_session and self.evidence is None:
            raise ValueError("reused directories require evidence")

    def canonical(self) -> dict:
        return {
            "relative_path": self.relative_path.value,
            "role": self.role.value,
            "kind": self.kind.value,
            "identity": (
                self.identity.canonical() if self.identity is not None else None
            ),
            "evidence": (
                self.evidence.canonical() if self.evidence is not None else None
            ),
            "created_by_session": bool(self.created_by_session),
        }


@dataclass(frozen=True, slots=True)
class TreeExpectedFile:
    relative_path: RelativePath
    sha256: str
    operation_id: OperationId
    identity: TreePhysicalIdentity | None = None
    evidence: TreeEvidenceReference | None = None
    kind: EntryKind = EntryKind.FILE

    def __post_init__(self) -> None:
        object.__setattr__(self, "relative_path", _coerce_path(self.relative_path))
        if self.kind is not EntryKind.FILE:
            raise ValueError("expected file kind must be FILE")
        if not self.operation_id:
            raise ValueError("operation_id is required")
        normalized = str(self.sha256 or "").lower()
        if not _SHA256_RE.fullmatch(normalized):
            raise ValueError("expected file requires a valid SHA-256 hash")
        object.__setattr__(self, "sha256", normalized)

    def canonical(self) -> dict:
        return {
            "relative_path": self.relative_path.value,
            "kind": self.kind.value,
            "sha256": self.sha256,
            "operation_id": str(self.operation_id),
            "identity": (
                self.identity.canonical() if self.identity is not None else None
            ),
            "evidence": (
                self.evidence.canonical() if self.evidence is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class TreeUncertainEffect:
    relative_path: RelativePath
    kind: EntryKind
    reason: str
    evidence: TreeEvidenceReference | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "relative_path", _coerce_path(self.relative_path))
        if self.kind not in {EntryKind.FILE, EntryKind.DIRECTORY}:
            raise ValueError("uncertain effect kind must be FILE or DIRECTORY")
        if not self.reason:
            raise ValueError("uncertain effect requires a reason")

    def canonical(self) -> dict:
        return {
            "relative_path": self.relative_path.value,
            "kind": self.kind.value,
            "reason": self.reason,
            "evidence": (
                self.evidence.canonical() if self.evidence is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class TreeDestinationExpectation:
    tree_id: str
    manifest_digest: str
    authorization_id: str
    workspace_id: WorkspaceId
    reference_id: ReferenceId
    analysis_id: AnalysisId
    direction: OperationDirection
    source_root_id: RootId
    destination_root_id: RootId
    source_root_path: str
    destination_root_path: str
    root_relative_path: RelativePath
    root_state: TreeDestinationRootState = TreeDestinationRootState.ABSENT
    root_identity: TreePhysicalIdentity | None = None
    expected_directories: tuple[TreeExpectedDirectory, ...] = ()
    expected_files: tuple[TreeExpectedFile, ...] = ()
    uncertain_effects: tuple[TreeUncertainEffect, ...] = ()
    root_evidence: TreeEvidenceReference | None = None
    allow_extra_entries: bool = False

    def __post_init__(self) -> None:
        for value, label in (
            (self.tree_id, "tree_id"),
            (self.authorization_id, "authorization_id"),
            (self.workspace_id, "workspace_id"),
            (self.reference_id, "reference_id"),
            (self.analysis_id, "analysis_id"),
        ):
            if not value:
                raise ValueError(f"{label} is required")
        if not _SHA256_RE.fullmatch(str(self.manifest_digest or "").lower()):
            raise ValueError("manifest_digest must be a SHA-256 digest")
        object.__setattr__(self, "manifest_digest", str(self.manifest_digest).lower())
        if not isinstance(self.direction, OperationDirection):
            raise ValueError("direction is invalid")
        if not isinstance(self.root_state, TreeDestinationRootState):
            raise ValueError("root_state is invalid")
        if not self.source_root_id or not self.destination_root_id:
            raise ValueError("source and destination root ids are required")
        if not self.source_root_path or not self.destination_root_path:
            raise ValueError("source and destination root paths are required")
        if not os.path.isabs(self.source_root_path):
            raise ValueError("source_root_path must be absolute")
        if not os.path.isabs(self.destination_root_path):
            raise ValueError("destination_root_path must be absolute")
        object.__setattr__(
            self, "root_relative_path", _coerce_path(self.root_relative_path)
        )
        if self.root_state is TreeDestinationRootState.ABSENT:
            if self.root_identity is not None:
                raise ValueError("absent root cannot have identity")
            if self.expected_directories or self.expected_files or self.uncertain_effects:
                raise ValueError("absent root cannot have destination effects")
        if self.root_state is TreeDestinationRootState.UNKNOWN:
            if self.root_identity is not None:
                raise ValueError("unknown root cannot have identity")
            if self.expected_directories or self.expected_files:
                raise ValueError("unknown root cannot have verified effects")

        root = self.root_relative_path.value
        if not all(
            isinstance(item, TreeExpectedDirectory)
            for item in self.expected_directories
        ):
            raise ValueError("expected_directories contains an invalid value")
        if not all(
            isinstance(item, TreeExpectedFile)
            for item in self.expected_files
        ):
            raise ValueError("expected_files contains an invalid value")
        if not all(
            isinstance(item, TreeUncertainEffect)
            for item in self.uncertain_effects
        ):
            raise ValueError("uncertain_effects contains an invalid value")
        directory_map: dict[str, TreeExpectedDirectory] = {}
        for directory in self.expected_directories:
            _require_under_root(directory.relative_path.value, root)
            if directory.relative_path.value == root:
                raise ValueError("root must be represented by root_state")
            if directory.relative_path.value in directory_map:
                raise ValueError(f"duplicate expected directory: {directory.relative_path.value}")
            directory_map[directory.relative_path.value] = directory
        file_map: dict[str, TreeExpectedFile] = {}
        for file_entry in self.expected_files:
            _require_under_root(file_entry.relative_path.value, root)
            if file_entry.relative_path.value == root:
                raise ValueError("root cannot be an expected file")
            if (
                file_entry.relative_path.value in directory_map
                or file_entry.relative_path.value in file_map
            ):
                raise ValueError(f"duplicate expected path: {file_entry.relative_path.value}")
            file_map[file_entry.relative_path.value] = file_entry
        uncertain_map: dict[str, TreeUncertainEffect] = {}
        for effect in self.uncertain_effects:
            _require_under_root(effect.relative_path.value, root)
            if effect.relative_path.value == root:
                raise ValueError("root cannot be an uncertain effect")
            if (
                effect.relative_path.value in directory_map
                or effect.relative_path.value in file_map
                or effect.relative_path.value in uncertain_map
            ):
                raise ValueError(f"duplicate uncertain effect: {effect.relative_path.value}")
            if any(
                effect.relative_path.value.startswith(path + "/")
                for path in file_map
            ):
                raise ValueError(
                    f"uncertain path is below an expected file: "
                    f"{effect.relative_path.value}"
                )
            uncertain_map[effect.relative_path.value] = effect

        for path in directory_map:
            _require_parent(path, root, directory_map)
        for path in file_map:
            _require_parent(path, root, directory_map)
        for path in uncertain_map:
            if path in file_map:
                raise ValueError(f"uncertain path conflicts with file: {path}")

    @classmethod
    def initial(
        cls,
        *,
        tree_id: str,
        manifest_digest: str,
        authorization_id: str,
        workspace_id: WorkspaceId,
        reference_id: ReferenceId,
        analysis_id: AnalysisId,
        direction: OperationDirection,
        source_root_id: RootId,
        destination_root_id: RootId,
        source_root_path: str,
        destination_root_path: str,
        root_relative_path: RelativePath,
    ) -> "TreeDestinationExpectation":
        return cls(
            tree_id=tree_id,
            manifest_digest=manifest_digest,
            authorization_id=authorization_id,
            workspace_id=workspace_id,
            reference_id=reference_id,
            analysis_id=analysis_id,
            direction=direction,
            source_root_id=source_root_id,
            destination_root_id=destination_root_id,
            source_root_path=source_root_path,
            destination_root_path=destination_root_path,
            root_relative_path=root_relative_path,
        )

    def with_root_present(
        self,
        identity: TreePhysicalIdentity | None = None,
        evidence: TreeEvidenceReference | None = None,
    ) -> "TreeDestinationExpectation":
        if self.root_state is not TreeDestinationRootState.ABSENT:
            raise ValueError("root must be initially absent")
        return replace(
            self,
            root_state=TreeDestinationRootState.PRESENT,
            root_identity=identity,
            root_evidence=evidence,
        )

    def with_directory(
        self, directory: TreeExpectedDirectory
    ) -> "TreeDestinationExpectation":
        if self.root_state is not TreeDestinationRootState.PRESENT:
            raise ValueError("root must be present before adding directories")
        return replace(
            self,
            expected_directories=(
                *self.expected_directories, directory,
            ),
        )

    def with_file(self, file_entry: TreeExpectedFile) -> "TreeDestinationExpectation":
        if self.root_state is not TreeDestinationRootState.PRESENT:
            raise ValueError("root must be present before adding files")
        return replace(
            self,
            expected_files=(
                *self.expected_files, file_entry,
            ),
        )

    def with_uncertain_effect(
        self, effect: TreeUncertainEffect
    ) -> "TreeDestinationExpectation":
        if self.root_state is TreeDestinationRootState.ABSENT:
            raise ValueError("cannot register uncertain effects without a root")
        return replace(
            self,
            uncertain_effects=(
                *self.uncertain_effects, effect,
            ),
        )

    def path_state(self, path: RelativePath | str) -> TreeExpectedPathState:
        relative = _coerce_path(path)
        if relative.value == self.root_relative_path.value:
            return {
                TreeDestinationRootState.ABSENT: TreeExpectedPathState.ROOT_ABSENT,
                TreeDestinationRootState.PRESENT: TreeExpectedPathState.ROOT_PRESENT,
                TreeDestinationRootState.UNKNOWN: TreeExpectedPathState.ROOT_UNKNOWN,
            }[self.root_state]
        if any(item.relative_path == relative for item in self.expected_directories):
            return TreeExpectedPathState.DIRECTORY
        if any(item.relative_path == relative for item in self.expected_files):
            return TreeExpectedPathState.FILE
        if any(item.relative_path == relative for item in self.uncertain_effects):
            return TreeExpectedPathState.UNCERTAIN
        return TreeExpectedPathState.ABSENT

    def canonical(self) -> dict:
        return {
            "tree_id": self.tree_id,
            "manifest_digest": self.manifest_digest,
            "authorization_id": self.authorization_id,
            "workspace_id": str(self.workspace_id),
            "reference_id": str(self.reference_id),
            "analysis_id": str(self.analysis_id),
            "direction": self.direction.value,
            "source_root_id": str(self.source_root_id),
            "destination_root_id": str(self.destination_root_id),
            "source_root_path": self.source_root_path,
            "destination_root_path": self.destination_root_path,
            "root_relative_path": self.root_relative_path.value,
            "root_state": self.root_state.value,
            "root_identity": (
                self.root_identity.canonical()
                if self.root_identity is not None else None
            ),
            "root_evidence": (
                self.root_evidence.canonical()
                if self.root_evidence is not None else None
            ),
            "allow_extra_entries": bool(self.allow_extra_entries),
            "expected_directories": [
                item.canonical()
                for item in sorted(
                    self.expected_directories,
                    key=lambda item: item.relative_path.value,
                )
            ],
            "expected_files": [
                item.canonical()
                for item in sorted(
                    self.expected_files,
                    key=lambda item: item.relative_path.value,
                )
            ],
            "uncertain_effects": [
                item.canonical()
                for item in sorted(
                    self.uncertain_effects,
                    key=lambda item: item.relative_path.value,
                )
            ],
        }

    @property
    def verified_effects(self) -> tuple[TreeExpectedDirectory | TreeExpectedFile, ...]:
        return (*self.expected_directories, *self.expected_files)


def _coerce_path(value: RelativePath | str) -> RelativePath:
    if isinstance(value, RelativePath):
        return value
    if not isinstance(value, str):
        raise ValueError("relative path is required")
    return RelativePath(value)


def _require_under_root(path: str, root: str) -> None:
    if path != root and not path.startswith(root + "/"):
        raise ValueError(f"path is outside the tree root: {path}")


def _require_parent(path: str, root: str, directories: dict) -> None:
    if path == root:
        return
    parent = path.rsplit("/", 1)[0] if "/" in path else root
    if parent != root and parent not in directories:
        raise ValueError(f"expected parent directory is missing: {parent}")
