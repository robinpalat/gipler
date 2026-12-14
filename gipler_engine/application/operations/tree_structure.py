"""Creation of authorized structural and empty directories for a tree."""
from __future__ import annotations

import os
import stat
import uuid

from ...contracts.directory_creation import (
    DirectoryCreationError,
    DirectoryPreparation,
    DirectoryCreator,
    DirectoryRecord,
)
from ...contracts.tree_durable import (
    TreeDirectoryCleanupState,
    TreeDirectoryEffectState,
    TreeDirectoryUnitState,
    TreeDirectoryVerificationState,
)
from ...domain.inventory.entries import EntryKind
from ...domain.operations.plan import PlanState
from ...domain.operations.tree import PlannedTreeOperation, TreeElementRole
from ...domain.operations.tree_execution import (
    TreeDirectoryResult,
    TreeDirectoryState,
    TreeStructureCreationResult,
)
from .target_reservations import ReservationOwner, TargetReservationRegistry


class DirectoryJournalError(RuntimeError):
    """A durable directory intent/result could not be persisted."""


class _DirectoryJournalAdapter:
    def __init__(self, journal, execution_id: str,
                 process_instance_id: str, fencing_token: int,
                 root_path: str) -> None:
        self.journal = journal
        self.execution_id = execution_id
        self.process_instance_id = process_instance_id
        self.fencing_token = int(fencing_token)
        self.root_path = root_path

    def unit_id(self, relative_path: str) -> str:
        return str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"gipler:tree-directory:{self.execution_id}:{relative_path}",
        ))

    def role(self, relative_path: str, role: TreeElementRole) -> str:
        if relative_path == self.root_path:
            return TreeElementRole.ROOT.value
        return role.value

    def intent(self, relative_path: str, role: TreeElementRole) -> None:
        self.journal.record_tree_directory_intent(
            self.execution_id,
            self.process_instance_id,
            self.fencing_token,
            self.unit_id(relative_path),
            relative_path,
            self.role(relative_path, role),
        )

    def reuse(
        self, relative_path: str, role: TreeElementRole,
        device: int, inode: int, mode: int,
    ) -> None:
        self.intent(relative_path, role)
        self.observed(relative_path, device, inode, mode)
        self.confirm(relative_path)

    def observed(self, relative_path: str, device: int,
                 inode: int, mode: int) -> None:
        self.journal.record_tree_directory_observed(
            self.execution_id,
            self.process_instance_id,
            self.fencing_token,
            self.unit_id(relative_path),
            device,
            inode,
            mode,
        )

    def confirm(self, relative_path: str) -> None:
        self.journal.confirm_tree_directory(
            self.execution_id,
            self.process_instance_id,
            self.fencing_token,
            self.unit_id(relative_path),
        )

    def failure(
        self,
        relative_path: str,
        state: str,
        effect_state: str,
        verification_state: str,
        detail: str,
        device: int = 0,
        inode: int = 0,
        mode: int = 0,
    ) -> None:
        self.journal.record_tree_directory_failure(
            self.execution_id,
            self.process_instance_id,
            self.fencing_token,
            self.unit_id(relative_path),
            state,
            effect_state,
            verification_state,
            detail,
            device=device,
            inode=inode,
            mode=mode,
        )

    def cleanup_intent(self, relative_path: str) -> None:
        self.journal.record_tree_directory_cleanup_intent(
            self.execution_id,
            self.process_instance_id,
            self.fencing_token,
            self.unit_id(relative_path),
        )

    def cleanup_result(
        self, relative_path: str, state: str, detail: str,
    ) -> None:
        self.journal.record_tree_directory_cleanup_result(
            self.execution_id,
            self.process_instance_id,
            self.fencing_token,
            self.unit_id(relative_path),
            state,
            detail,
        )


class TreeStructureCreationService:
    """Create only the directory structure of an authorized tree manifest."""

    def __init__(
        self,
        directory_creator: DirectoryCreator,
        reservations: TargetReservationRegistry,
    ) -> None:
        self.directory_creator = directory_creator
        self.reservations = reservations

    def create_structure(
        self,
        tree: PlannedTreeOperation,
        owner: ReservationOwner,
        *,
        cancellation: object | None = None,
        journal: object | None = None,
        execution_id: str = "",
        process_instance_id: str = "",
        fencing_token: int = 0,
        authority_validator: object | None = None,
    ) -> TreeStructureCreationResult:
        auth = tree.authorization
        if tree.state is not PlanState.AUTHORIZED or auth is None:
            return self._blocked(tree, (), "tree plan is not authorized")
        if auth.tree_id != tree.tree_id or auth.manifest_digest != tree.manifest_digest:
            return self._blocked(tree, (), "tree authorization does not match manifest")
        if not auth.destination_root_path:
            return self._blocked(tree, (), "destination root is not authorized")

        empty_paths = {
            item.relative_path.value for item in tree.eligible_empty_directories
        }
        partial = bool(auth.selected_element_paths)
        authorized_paths = (
            set(auth.authorized_element_paths) if partial else None
        )
        structural: list[tuple[str, TreeElementRole]] = []
        empty: list[tuple[str, TreeElementRole]] = []
        blockers: list[str] = []
        for element in tree.elements:
            if element.eligibility.value != "ELIGIBLE":
                continue
            if element.kind is not EntryKind.DIRECTORY:
                continue
            if element.role not in {
                TreeElementRole.ROOT,
                TreeElementRole.STRUCTURAL_DIRECTORY,
                TreeElementRole.EMPTY_DIRECTORY,
            }:
                continue
            role = (
                TreeElementRole.EMPTY_DIRECTORY
                if element.relative_path.value in empty_paths
                else TreeElementRole.STRUCTURAL_DIRECTORY
            )
            path = element.relative_path.value
            if authorized_paths is not None and path not in authorized_paths:
                continue
            is_root = element.role is TreeElementRole.ROOT
            if role is TreeElementRole.STRUCTURAL_DIRECTORY:
                structural.append((path, role))
                if (
                    not is_root
                    and path not in set(auth.authorized_structural_directories)
                ):
                    blockers.append(f"directory is not authorized as structural: {path}")
            else:
                empty.append((path, role))
                if (
                    not is_root
                    and path not in set(auth.authorized_empty_directories)
                ):
                    blockers.append(f"directory is not authorized as empty: {path}")

        structural.sort(key=lambda item: (item[0].count("/"), item[0]))
        empty.sort(key=lambda item: (item[0].count("/"), item[0]))
        expected = structural + empty
        elements_by_path = {
            item.relative_path.value: item for item in tree.elements
        }
        reused_paths = {
            path for path, item in elements_by_path.items()
            if item.reused
        }
        if not expected:
            return self._blocked(tree, (), "tree has no authorized directories")
        if blockers:
            return self._blocked(tree, expected, "; ".join(blockers))

        destination_root = auth.destination_root_path
        root_path = os.path.join(
            destination_root, *tree.root_relative_path.value.split("/")
        )
        if not self.reservations.owner_covers(root_path, owner):
            return self._blocked(tree, expected, "tree destination is not reserved by owner")

        results: list[TreeDirectoryResult] = []
        created_preparations: list[DirectoryPreparation] = []
        created_identities: dict[str, tuple[int, int]] = {}
        directory_journal = (
            _DirectoryJournalAdapter(
                journal, str(execution_id), str(process_instance_id),
                int(fencing_token), tree.root_relative_path.value,
            )
            if journal is not None else None
        )
        for index, (relative_path, role) in enumerate(expected):
            if self._cancelled(cancellation):
                return self._finish(
                    tree,
                    results,
                    expected[index:],
                    created_preparations,
                    cancelled=True,
                    blocker="cancellation requested",
                    journal=directory_journal,
                )
            if not self.reservations.owner_covers(root_path, owner):
                return self._finish(
                    tree,
                    results,
                    expected[index:],
                    created_preparations,
                    blocker="tree destination reservation is no longer valid",
                    journal=directory_journal,
                )
            if authority_validator is not None:
                try:
                    authority_validator()
                except Exception as exc:
                    return self._finish(
                        tree,
                        results,
                        expected[index:],
                        created_preparations,
                        blocker=(
                            "durable authority is unavailable before directory "
                            f"effect: {type(exc).__name__}: {exc}"
                        ),
                        journal=directory_journal,
                    )
            if relative_path in reused_paths:
                element = elements_by_path[relative_path]
                try:
                    record = self._existing_directory_record(
                        destination_root, relative_path,
                        int(element.destination_device),
                        int(element.destination_inode),
                    )
                except DirectoryCreationError as exc:
                    results.append(TreeDirectoryResult(
                        relative_path=relative_path,
                        role=role,
                        state=TreeDirectoryState.BLOCKED,
                        detail=str(exc),
                    ))
                    return self._finish(
                        tree, results, expected[index + 1:],
                        created_preparations, blocker=str(exc),
                        journal=directory_journal,
                    )
                if directory_journal is not None:
                    try:
                        directory_journal.reuse(
                            relative_path, role, record.device,
                            record.inode, record.mode,
                        )
                    except Exception as exc:
                        raise DirectoryJournalError(
                            "reused directory evidence could not be persisted: "
                            f"{relative_path}: {type(exc).__name__}: {exc}"
                        ) from exc
                results.append(TreeDirectoryResult(
                    relative_path=relative_path,
                    role=role,
                    state=TreeDirectoryState.REUSED,
                    device=record.device,
                    inode=record.inode,
                    detail="reused existing directory",
                ))
                created_identities[relative_path] = (
                    record.device, record.inode
                )
                continue
            if directory_journal is not None:
                try:
                    directory_journal.intent(relative_path, role)
                except Exception as exc:
                    raise DirectoryJournalError(
                        "directory intent could not be persisted before mkdir: "
                        f"{relative_path}: {type(exc).__name__}: {exc}"
                    ) from exc
            try:
                preparation = self.directory_creator.prepare_directory(
                    destination_root,
                    relative_path,
                    cancellation=cancellation,
                    expected_identities=dict(created_identities),
                )
            except DirectoryCreationError as exc:
                if exc.preparation.created:
                    created_preparations.append(exc.preparation)
                state = self._state_for_error(exc)
                if directory_journal is not None:
                    try:
                        record = (
                            exc.preparation.created[0]
                            if exc.preparation.created else None
                        )
                        if record is not None:
                            directory_journal.observed(
                                relative_path, record.device, record.inode,
                                record.mode,
                            )
                        unit_state, effect, verification = (
                            self._journal_failure_classification(state)
                        )
                        directory_journal.failure(
                            relative_path,
                            unit_state,
                            effect,
                            verification,
                            str(exc),
                            device=record.device if record is not None else 0,
                            inode=record.inode if record is not None else 0,
                            mode=record.mode if record is not None else 0,
                        )
                    except Exception as journal_exc:
                        raise DirectoryJournalError(
                            "directory failure evidence could not be persisted: "
                            f"{relative_path}: "
                            f"{type(journal_exc).__name__}: {journal_exc}"
                        ) from journal_exc
                results.append(TreeDirectoryResult(
                    relative_path=relative_path,
                    role=role,
                    state=state,
                    detail=str(exc),
                ))
                return self._finish(
                    tree,
                    results,
                    expected[index + 1:],
                    created_preparations,
                    cancelled=exc.cancelled,
                    blocker=str(exc),
                    journal=directory_journal,
                )
            record = preparation.created[0] if preparation.created else None
            if record is None:
                if directory_journal is not None:
                    try:
                        directory_journal.failure(
                            relative_path,
                            TreeDirectoryUnitState.AMBIGUOUS.value,
                            TreeDirectoryEffectState.AMBIGUOUS.value,
                            TreeDirectoryVerificationState.AMBIGUOUS.value,
                            "directory creation was not verified",
                        )
                    except Exception as journal_exc:
                        raise DirectoryJournalError(
                            "unverified directory evidence could not be persisted: "
                            f"{relative_path}: "
                            f"{type(journal_exc).__name__}: {journal_exc}"
                        ) from journal_exc
                results.append(TreeDirectoryResult(
                    relative_path=relative_path,
                    role=role,
                    state=TreeDirectoryState.FAILED,
                    detail="directory creation was not verified",
                ))
                return self._finish(
                    tree,
                    results,
                    expected[index + 1:],
                    created_preparations,
                    blocker="directory creation was not verified",
                    journal=directory_journal,
                )
            if directory_journal is not None:
                try:
                    directory_journal.observed(
                        relative_path, record.device, record.inode, record.mode
                    )
                    directory_journal.confirm(relative_path)
                except Exception as journal_exc:
                    raise DirectoryJournalError(
                        "directory confirmation could not be persisted: "
                        f"{relative_path}: "
                        f"{type(journal_exc).__name__}: {journal_exc}"
                    ) from journal_exc
            results.append(TreeDirectoryResult(
                relative_path=relative_path,
                role=role,
                state=TreeDirectoryState.CREATED,
                device=record.device,
                inode=record.inode,
                detail="created",
            ))
            created_preparations.append(preparation)
            created_identities[relative_path] = (record.device, record.inode)

        if self._cancelled(cancellation):
            return self._finish(
                tree,
                results,
                (),
                created_preparations,
                cancelled=True,
                blocker="cancellation requested",
                journal=directory_journal,
            )
        return self._finish(
            tree, results, (), created_preparations,
            journal=directory_journal,
        )

    def _finish(
        self,
        tree: PlannedTreeOperation,
        results: list[TreeDirectoryResult],
        remaining: list[tuple[str, TreeElementRole]],
        created_preparations: list[DirectoryPreparation],
        *,
        cancelled: bool = False,
        blocker: str = "",
        journal: _DirectoryJournalAdapter | None = None,
    ) -> TreeStructureCreationResult:
        blockers: list[str] = []
        if blocker:
            blockers.append(blocker)
        for relative_path, role in remaining:
            results.append(TreeDirectoryResult(
                relative_path=relative_path,
                role=role,
                state=TreeDirectoryState.NOT_EXECUTED,
                detail=blocker or "not executed",
            ))
        cleanup_complete = True
        if created_preparations and (cancelled or blocker):
            if journal is not None:
                try:
                    for preparation in created_preparations:
                        for record in preparation.created:
                            journal.cleanup_intent(record.relative_path)
                except Exception as exc:
                    cleanup_complete = False
                    blockers.append(
                        "directory cleanup intent could not be persisted: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    created_preparations = []
            for preparation in reversed(created_preparations):
                report = self.directory_creator.cleanup(
                    preparation, in_use=lambda _path: False
                )
                if journal is not None:
                    removed = set(report.removed)
                    try:
                        for record in preparation.created:
                            if record.absolute_path in removed:
                                journal.cleanup_result(
                                    record.relative_path,
                                    TreeDirectoryCleanupState.CLEANED_CONFIRMED.value,
                                    report.message,
                                )
                            else:
                                cleanup_state = (
                                    TreeDirectoryCleanupState.CLEANUP_FAILED.value
                                    if report.safe
                                    else TreeDirectoryCleanupState.CLEANUP_AMBIGUOUS.value
                                )
                                journal.cleanup_result(
                                    record.relative_path,
                                    cleanup_state,
                                    report.message,
                                )
                    except Exception as exc:
                        cleanup_complete = False
                        blockers.append(
                            "directory cleanup result could not be persisted: "
                            f"{type(exc).__name__}: {exc}"
                        )
                        break
                if not report.complete:
                    cleanup_complete = False
                    blockers.append(report.message or "directory cleanup incomplete")
        completed = bool(results) and all(
            item.state in {
                TreeDirectoryState.CREATED, TreeDirectoryState.REUSED,
            }
            for item in results
        ) and not cancelled and not blockers
        return TreeStructureCreationResult(
            tree_id=tree.tree_id,
            authorization_id=(
                tree.authorization.authorization_id
                if tree.authorization is not None else ""
            ),
            manifest_digest=tree.manifest_digest,
            directories=tuple(results),
            completed=completed,
            cancelled=cancelled,
            cleanup_complete=cleanup_complete,
            blockers=tuple(dict.fromkeys(blockers)),
        )

    @staticmethod
    def _existing_directory_record(
        destination_root: str, relative_path: str,
        expected_device: int, expected_inode: int,
    ):
        current = os.path.abspath(destination_root)
        parts = relative_path.split("/")
        try:
            for part in parts:
                current = os.path.join(current, part)
                st = os.lstat(current)
                if stat.S_ISLNK(st.st_mode):
                    raise DirectoryCreationError(
                        DirectoryPreparation(
                            destination_root, relative_path, "", {}
                        ),
                        f"existing directory is a symlink: {relative_path}",
                        code="UNSAFE_TARGET",
                    )
                if not stat.S_ISDIR(st.st_mode):
                    raise DirectoryCreationError(
                        DirectoryPreparation(
                            destination_root, relative_path, "", {}
                        ),
                        f"existing path is not a directory: {relative_path}",
                        code="UNSAFE_TARGET",
                    )
        except DirectoryCreationError:
            raise
        except OSError as exc:
            raise DirectoryCreationError(
                DirectoryPreparation(destination_root, relative_path, "", {}),
                f"existing directory is unavailable: {relative_path}: {exc}",
                code="UNSAFE_TARGET",
            ) from exc
        if expected_device and expected_inode and (
            int(st.st_dev), int(st.st_ino)
        ) != (int(expected_device), int(expected_inode)):
            raise DirectoryCreationError(
                DirectoryPreparation(destination_root, relative_path, "", {}),
                f"existing directory identity changed: {relative_path}",
                code="IDENTITY_CHANGED",
            )
        return DirectoryRecord(
            relative_path=relative_path,
            absolute_path=current,
            device=int(st.st_dev),
            inode=int(st.st_ino),
            mode=int(st.st_mode),
            order=len(parts),
        )

    def _blocked(
        self,
        tree: PlannedTreeOperation,
        expected: list[tuple[str, TreeElementRole]],
        reason: str,
    ) -> TreeStructureCreationResult:
        results = tuple(
            TreeDirectoryResult(
                relative_path=path,
                role=role,
                state=TreeDirectoryState.NOT_EXECUTED,
                detail=reason,
            )
            for path, role in expected
        )
        return TreeStructureCreationResult(
            tree_id=tree.tree_id,
            authorization_id=(
                tree.authorization.authorization_id
                if tree.authorization is not None else ""
            ),
            manifest_digest=tree.manifest_digest,
            directories=results,
            completed=False,
            cleanup_complete=True,
            blockers=(reason,),
        )

    @staticmethod
    def _journal_failure_classification(
        state: TreeDirectoryState,
    ) -> tuple[str, str, str]:
        if state is TreeDirectoryState.NOT_EXECUTED:
            return (
                TreeDirectoryUnitState.NOT_APPLIED.value,
                TreeDirectoryEffectState.ABSENT.value,
                TreeDirectoryVerificationState.INVALID.value,
            )
        if state is TreeDirectoryState.BLOCKED:
            return (
                TreeDirectoryUnitState.FAILED.value,
                TreeDirectoryEffectState.ABSENT.value,
                TreeDirectoryVerificationState.INVALID.value,
            )
        return (
            TreeDirectoryUnitState.AMBIGUOUS.value,
            TreeDirectoryEffectState.AMBIGUOUS.value,
            TreeDirectoryVerificationState.AMBIGUOUS.value,
        )

    @staticmethod
    def _state_for_error(exc: DirectoryCreationError) -> TreeDirectoryState:
        if exc.cancelled or exc.code == "CANCELLED":
            return TreeDirectoryState.NOT_EXECUTED
        if exc.code in {
            "EXISTS", "MISSING_ANCESTOR", "UNSAFE_ANCESTOR",
            "UNSAFE_TARGET", "UNSAFE_ROOT", "INVALID_PATH",
            "IDENTITY_CHANGED",
        }:
            return TreeDirectoryState.BLOCKED
        return TreeDirectoryState.FAILED

    @staticmethod
    def _cancelled(cancellation: object | None) -> bool:
        return cancellation is not None and bool(
            getattr(cancellation, "cancelled", False)
        )
