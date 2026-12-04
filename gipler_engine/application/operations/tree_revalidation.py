"""Read-only physical revalidation of one authorized tree manifest."""
from __future__ import annotations

import os

from ...contracts.dto import CaptureRequest
from ...contracts.errors import NotFound
from ...domain.analysis.captures import CaptureStatus, InventoryCapture
from ...domain.inventory.entries import EntryKind
from ...domain.operations.plan import OperationDirection, PlanState
from ...domain.operations.tree import (
    PlannedTreeOperation,
    TreeAuthorization,
    TreeEligibility,
    TreeElementRole,
    resolve_tree_selection,
)
from ...domain.operations.tree_session import (
    TreeDestinationExpectation,
    TreeDestinationRootState,
    TreePhysicalIdentity,
)
from ...domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from ...domain.shared.availability import RootAvailability
from ..analysis.capture import InventoryCaptureService
from .planning import OperationPlanStore


class TreeRevalidationService:
    """Check that physical roots still match an authorized tree manifest.

    The service is read-only. It reuses InventoryCaptureService, which performs
    descriptor-relative scanning and hashing without following symlinks.
    """

    def __init__(
        self,
        store: OperationPlanStore,
        inventory_capture: InventoryCaptureService,
    ) -> None:
        self.store = store
        self.inventory_capture = inventory_capture

    def revalidate(
        self,
        tree_id: str,
        *,
        source_root_path: str | None = None,
        destination_root_path: str | None = None,
        workspace_id: str | None = None,
        reference_id: str | None = None,
        analysis_id: str | None = None,
        master_capture_id: str | None = None,
        reference_capture_id: str | None = None,
        rules_revision_id: str | None = None,
        direction: OperationDirection | None = None,
        expectation: TreeDestinationExpectation | None = None,
        cancellation: object | None = None,
    ) -> TreeRevalidationResult:
        tree = self.store.get_tree(tree_id)
        auth = tree.authorization
        stale: list[str] = []
        if tree.state is not PlanState.AUTHORIZED or auth is None:
            stale.append("tree plan is not authorized")
        elif not self._authorization_matches(tree, auth):
            stale.append("tree authorization does not match manifest")
        self._check_context(
            tree, auth, stale,
            workspace_id=workspace_id,
            reference_id=reference_id,
            analysis_id=analysis_id,
            master_capture_id=master_capture_id,
            reference_capture_id=reference_capture_id,
            rules_revision_id=rules_revision_id,
            direction=direction,
        )
        source_root = source_root_path or (auth.source_root_path if auth else "")
        destination_root = destination_root_path or (
            auth.destination_root_path if auth else ""
        )
        if auth is not None and source_root_path is not None:
            if self._path_key(source_root_path) != self._path_key(auth.source_root_path):
                stale.append("source physical root changed")
        if auth is not None and destination_root_path is not None:
            if self._path_key(destination_root_path) != self._path_key(
                auth.destination_root_path
            ):
                stale.append("destination physical root changed")
        if stale:
            return self._result(
                tree, auth, TreeRevalidationState.STALE,
                stale_reasons=tuple(dict.fromkeys(stale)),
            )
        if auth is None:
            return self._result(
                tree, auth, TreeRevalidationState.STALE,
                stale_reasons=("tree plan is not authorized",),
            )
        if expectation is not None and not self._expectation_matches_tree(
            expectation, tree, auth
        ):
            return self._result(
                tree, auth, TreeRevalidationState.BLOCKED,
                blockers=("destination expectation does not match tree",),
            )
        if not source_root or not destination_root:
            return self._result(
                tree, auth, TreeRevalidationState.BLOCKED,
                blockers=("source and destination roots are required",),
            )

        try:
            source_capture = self._capture(
                tree, str(tree.source_root_id), source_root, cancellation
            )
        except Exception as exc:
            return self._result(
                tree, auth, TreeRevalidationState.PARTIAL,
                uncertainties=(f"source inspection failed: {type(exc).__name__}: {exc}",),
                source_root_path=source_root,
                destination_root_path=destination_root,
            )
        if not self._root_usable(source_capture):
            return self._result(
                tree, auth, TreeRevalidationState.BLOCKED,
                blockers=(f"source root is unavailable or unsafe: {self._root_reason(source_capture)}",),
                source_root_path=source_root,
                destination_root_path=destination_root,
            )

        try:
            destination_capture = self._capture(
                tree, str(tree.destination_root_id), destination_root, cancellation
            )
        except Exception as exc:
            return self._result(
                tree, auth, TreeRevalidationState.PARTIAL,
                uncertainties=(f"destination inspection failed: {type(exc).__name__}: {exc}",),
                source_root_path=source_root,
                destination_root_path=destination_root,
            )
        if not self._root_usable(destination_capture):
            return self._result(
                tree, auth, TreeRevalidationState.BLOCKED,
                blockers=(f"destination root is unavailable or unsafe: {self._root_reason(destination_capture)}",),
                source_root_path=source_root,
                destination_root_path=destination_root,
            )

        source_map = {entry.relative_path.value: entry for entry in source_capture.entries}
        destination_map = {
            entry.relative_path.value: entry for entry in destination_capture.entries
        }
        root_path = tree.root_relative_path.value
        blockers: list[str] = []
        stale_reasons: list[str] = []
        uncertainties: list[str] = []
        missing: list[str] = []
        new: list[str] = []
        type_changes: list[str] = []
        hash_changes: list[str] = []
        identity_changes: list[str] = []
        modified: set[str] = set()

        source_complete = self._capture_complete(source_capture)
        if not source_complete:
            uncertainties.append("source inspection is incomplete")
        if not destination_capture.result.secure:
            uncertainties.append("destination inspection is not descriptor-secure")

        root_entry = source_map.get(root_path)
        if root_entry is None:
            if source_complete:
                blockers.append("source tree root disappeared")
            else:
                uncertainties.append("source tree root could not be confirmed")
        elif root_entry.kind is EntryKind.SYMLINK:
            blockers.append("source tree root became a symlink")
        elif root_entry.kind is not EntryKind.DIRECTORY:
            blockers.append("source tree root is no longer a directory")
        self._check_ancestors(
            tree.root_relative_path.value, source_map, blockers,
            uncertainties, source_complete, label="source",
        )
        if root_entry is not None and root_entry.kind is EntryKind.DIRECTORY:
            self._check_directory_identity(
                next(
                    (item for item in tree.elements
                     if item.relative_path.value == root_path),
                    None,
                ),
                root_entry,
                identity_changes,
                blockers,
                uncertainties,
            )

        authorized_paths = (
            set(auth.authorized_element_paths)
            if auth.selected_element_paths else None
        )
        selected_directories = (
            {
                path for path in auth.selected_element_paths
                if any(
                    item.relative_path.value == path
                    and item.kind is EntryKind.DIRECTORY
                    for item in tree.elements
                )
            }
            if auth.selected_element_paths else set()
        )
        all_manifest_paths = {
            item.relative_path.value for item in tree.elements
        }
        manifest_paths = {
            item.relative_path.value for item in tree.elements
            if item.operation_kind != "DELETE"
        }
        if authorized_paths is not None:
            manifest_paths &= authorized_paths
        source_scope = {
            path: entry for path, entry in source_map.items()
            if (path == root_path or path.startswith(root_path + "/"))
            and (
                authorized_paths is None
                or path in authorized_paths
                or any(
                    path.startswith(directory + "/")
                    for directory in selected_directories
                )
            )
        }
        current_paths = set(source_scope)
        new = sorted(current_paths - all_manifest_paths)
        if new:
            stale_reasons.append("new source entries exist inside the tree")
            for path in new:
                entry = source_scope.get(path)
                if entry is not None and entry.kind is EntryKind.SYMLINK:
                    blockers.append(f"new symlink inside tree: {path}")
        missing_paths = sorted(manifest_paths - current_paths)
        if missing_paths:
            missing.extend(missing_paths)
            if source_complete:
                stale_reasons.append("authorized source entries disappeared")
            else:
                uncertainties.append("source entries are missing from an incomplete inspection")

        for element in tree.elements:
            path = element.relative_path.value
            if authorized_paths is not None and path not in authorized_paths:
                continue
            current = source_scope.get(path)
            if current is None:
                continue
            expected_kind = element.kind
            if current.kind is not expected_kind:
                type_changes.append(path)
                modified.add(path)
                if current.kind is EntryKind.SYMLINK:
                    blockers.append(f"symlink replaced tree element: {path}")
                else:
                    stale_reasons.append(f"tree element type changed: {path}")
                continue
            if expected_kind is EntryKind.DIRECTORY:
                self._check_directory_identity(
                    element, current, identity_changes, blockers, uncertainties
                )
            elif expected_kind is EntryKind.FILE:
                expected_hash = element.source_hash
                current_hash = (
                    current.fingerprint.value
                    if current.fingerprint is not None else ""
                )
                if not expected_hash:
                    uncertainties.append(
                        f"expected hash unavailable in manifest: {path}"
                    )
                elif not current_hash:
                    uncertainties.append(f"hash unavailable for {path}")
                elif current_hash != expected_hash:
                    hash_changes.append(path)
                    modified.add(path)
                    stale_reasons.append(f"content hash changed: {path}")

        dest_scope = {
            path: entry for path, entry in destination_map.items()
            if path == root_path or path.startswith(root_path + "/")
        }
        if expectation is None:
            root_element = next(
                (
                    item for item in tree.elements
                    if item.relative_path.value == root_path
                ),
                None,
            )
            if root_element is not None and root_element.reused:
                self._check_merge_destination(
                    tree,
                    root_element,
                    source_map,
                    destination_map,
                    dest_scope,
                    root_path,
                    self._capture_complete(destination_capture),
                    blockers,
                    stale_reasons,
                    uncertainties,
                    identity_changes,
                    modified,
                )
            elif root_path in dest_scope:
                blockers.append("destination tree root already exists")
            else:
                self._check_ancestors(
                    tree.root_relative_path.value, destination_map, blockers,
                    uncertainties, self._capture_complete(destination_capture),
                    label="destination",
                )
        else:
            self._check_expected_destination(
                expectation,
                destination_map,
                dest_scope,
                root_path,
                self._capture_complete(destination_capture),
                blockers,
                stale_reasons,
                uncertainties,
                missing,
                new,
                type_changes,
                hash_changes,
                identity_changes,
                modified,
            )
        if not self._capture_complete(destination_capture):
            uncertainties.append("destination inspection is incomplete")

        modified.update(identity_changes)
        # Directory identity changes are blockers by policy, not silent stale.
        if identity_changes:
            blockers.append("directory identity changed inside the tree")

        if blockers:
            state = TreeRevalidationState.BLOCKED
        elif stale_reasons:
            state = TreeRevalidationState.STALE
        elif uncertainties:
            state = TreeRevalidationState.PARTIAL
        else:
            state = TreeRevalidationState.VALID
        return self._result(
            tree,
            auth,
            state,
            source_root_path=source_root,
            destination_root_path=destination_root,
            checked_elements=tuple(sorted(manifest_paths)),
            modified_elements=tuple(sorted(modified)),
            missing_elements=tuple(missing),
            new_entries=tuple(new),
            type_changes=tuple(sorted(set(type_changes))),
            hash_changes=tuple(sorted(set(hash_changes))),
            directory_identity_changes=tuple(sorted(set(identity_changes))),
            stale_reasons=tuple(dict.fromkeys(stale_reasons)),
            blockers=tuple(dict.fromkeys(blockers)),
            uncertainties=tuple(dict.fromkeys(uncertainties)),
        )

    def _capture(
        self, tree: PlannedTreeOperation, root_id: str, root_path: str,
        cancellation: object | None,
    ) -> InventoryCapture:
        return self.inventory_capture.capture(CaptureRequest(
            root_id=root_id,
            root_path=root_path,
            revision_id=tree.manifest_digest,
            cancellation=cancellation,
        ))

    @staticmethod
    def _expectation_matches_tree(
        expectation: TreeDestinationExpectation,
        tree: PlannedTreeOperation,
        auth: TreeAuthorization,
    ) -> bool:
        root_element = next(
            (
                item for item in tree.elements
                if item.relative_path == tree.root_relative_path
            ),
            None,
        )
        expected_allow_extra = bool(
            root_element is not None and root_element.reused
        )
        return (
            expectation.tree_id == tree.tree_id
            and expectation.manifest_digest == tree.manifest_digest
            and expectation.authorization_id == auth.authorization_id
            and str(expectation.workspace_id) == str(tree.workspace_id)
            and str(expectation.reference_id) == str(tree.reference_id)
            and str(expectation.analysis_id) == str(tree.analysis_id)
            and expectation.direction is tree.direction
            and expectation.allow_extra_entries is expected_allow_extra
            and expectation.root_relative_path == tree.root_relative_path
            and expectation.source_root_id == tree.source_root_id
            and expectation.destination_root_id == tree.destination_root_id
            and expectation.source_root_path == tree.source_root_path
            and expectation.destination_root_path == tree.destination_root_path
        )

    @staticmethod
    def _authorization_matches(
        tree: PlannedTreeOperation, auth: TreeAuthorization
    ) -> bool:
        if auth.selected_element_paths:
            selection = resolve_tree_selection(
                tree, auth.selected_element_paths
            )
            if selection.errors:
                return False
            eligible = selection.authorized_element_paths
            file_ids = selection.authorized_file_operation_ids
            structural = selection.authorized_structural_directories
            empty = selection.authorized_empty_directories
            if auth.selected_element_paths != selection.selected_element_paths:
                return False
        else:
            eligible = tuple(
                item.relative_path.value for item in tree.elements
                if item.eligibility is TreeEligibility.ELIGIBLE
            )
            file_ids = tree.file_operation_ids
            structural = tuple(
                item.relative_path.value for item in tree.elements
                if item.eligibility is TreeEligibility.ELIGIBLE
                and item.role is TreeElementRole.STRUCTURAL_DIRECTORY
            )
            empty = tuple(
                item.relative_path.value for item in tree.eligible_empty_directories
            )
        return (
            auth.tree_id == tree.tree_id
            and auth.manifest_digest == tree.manifest_digest
            and auth.workspace_id == tree.workspace_id
            and auth.reference_id == tree.reference_id
            and auth.analysis_id == tree.analysis_id
            and auth.direction is tree.direction
            and auth.root_relative_path == tree.root_relative_path
            and auth.source_root_id == tree.source_root_id
            and auth.destination_root_id == tree.destination_root_id
            and auth.source_root_path == tree.source_root_path
            and auth.destination_root_path == tree.destination_root_path
            and auth.master_capture_id == tree.master_capture_id
            and auth.reference_capture_id == tree.reference_capture_id
            and auth.rules_revision_id == tree.rules_revision_id
            and auth.authorized_element_paths == eligible
            and auth.authorized_file_operation_ids == file_ids
            and auth.authorized_structural_directories == structural
            and auth.authorized_empty_directories == empty
        )

    @staticmethod
    def _check_context(
        tree: PlannedTreeOperation,
        auth: TreeAuthorization | None,
        stale: list[str],
        *,
        workspace_id: str | None,
        reference_id: str | None,
        analysis_id: str | None,
        master_capture_id: str | None,
        reference_capture_id: str | None,
        rules_revision_id: str | None,
        direction: OperationDirection | None,
    ) -> None:
        checks = (
            ("workspace", workspace_id, str(tree.workspace_id)),
            ("reference", reference_id, str(tree.reference_id)),
            ("analysis", analysis_id, str(tree.analysis_id)),
            ("master capture", master_capture_id, tree.master_capture_id),
            ("reference capture", reference_capture_id, tree.reference_capture_id),
            ("membership revision", rules_revision_id, tree.rules_revision_id),
        )
        for label, supplied, expected in checks:
            if supplied is not None and supplied != expected:
                stale.append(f"{label} changed")
        if direction is not None and direction is not tree.direction:
            stale.append("tree direction changed")

    @staticmethod
    def _path_key(value: str) -> str:
        return os.path.normcase(os.path.abspath(value))

    @staticmethod
    def _root_usable(capture: InventoryCapture) -> bool:
        return (
            capture.result.status is not CaptureStatus.INVALID
            and capture.result.availability
            in (RootAvailability.AVAILABLE, RootAvailability.PARTIALLY_READABLE)
        )

    @staticmethod
    def _root_reason(capture: InventoryCapture) -> str:
        return (
            capture.result.errors[0]
            if capture.result.errors else capture.result.availability.value
        )

    @staticmethod
    def _capture_complete(capture: InventoryCapture) -> bool:
        return (
            capture.result.status is CaptureStatus.COMPLETE
            and capture.result.secure
            and not capture.result.cancelled
        )

    @staticmethod
    def _check_ancestors(
        root_relative_path: str,
        entries: dict[str, object],
        blockers: list[str],
        uncertainties: list[str],
        complete: bool,
        *,
        label: str,
    ) -> None:
        parts = root_relative_path.split("/")[:-1]
        current = ""
        for part in parts:
            current = f"{current}/{part}" if current else part
            entry = entries.get(current)
            if entry is None:
                if not complete:
                    uncertainties.append(f"{label} ancestor could not be confirmed: {current}")
                continue
            if entry.kind is EntryKind.SYMLINK:
                blockers.append(f"{label} ancestor is a symlink: {current}")
            elif entry.kind is not EntryKind.DIRECTORY:
                blockers.append(f"{label} ancestor is not a directory: {current}")

    def _check_merge_destination(
        self,
        tree: PlannedTreeOperation,
        root_element,
        source_map: dict,
        destination_map: dict,
        dest_scope: dict,
        root_path: str,
        complete: bool,
        blockers: list[str],
        stale_reasons: list[str],
        uncertainties: list[str],
        identity_changes: list[str],
        modified: set[str],
    ) -> None:
        """Validate an existing destination root without forbidding extras."""
        root_entry = destination_map.get(root_path)
        if root_entry is None:
            if complete:
                blockers.append("destination tree root disappeared")
            else:
                uncertainties.append(
                    "existing destination root could not be confirmed"
                )
            return
        if root_entry.kind is EntryKind.SYMLINK:
            blockers.append("destination tree root is a symlink")
            return
        if root_entry.kind is not EntryKind.DIRECTORY:
            blockers.append("destination tree root is not a directory")
            return
        if root_element.destination_device and root_element.destination_inode:
            self._check_identity(
                TreePhysicalIdentity(
                    root_element.destination_device,
                    root_element.destination_inode,
                ),
                root_entry,
                root_path,
                blockers,
                uncertainties,
                identity_changes,
                "destination root",
            )
        authorized_paths = (
            set(auth.authorized_element_paths)
            if (auth := tree.authorization) is not None
            and auth.selected_element_paths else None
        )
        for element in tree.elements:
            if element.relative_path.value == root_path:
                continue
            if element.eligibility not in {
                TreeEligibility.ELIGIBLE, TreeEligibility.DELETABLE,
            }:
                continue
            if (
                authorized_paths is not None
                and element.relative_path.value not in authorized_paths
            ):
                continue
            path = element.relative_path.value
            current = destination_map.get(path)
            if element.reused:
                if current is None:
                    if complete:
                        blockers.append(
                            f"expected reused directory disappeared: {path}"
                        )
                    else:
                        uncertainties.append(
                            f"expected reused directory not confirmed: {path}"
                        )
                    continue
                if current.kind is EntryKind.SYMLINK:
                    blockers.append(f"reused directory is a symlink: {path}")
                    continue
                if current.kind is not EntryKind.DIRECTORY:
                    blockers.append(f"reused directory changed type: {path}")
                    continue
                if element.destination_device and element.destination_inode:
                    self._check_identity(
                        TreePhysicalIdentity(
                            element.destination_device,
                            element.destination_inode,
                        ),
                        current,
                        path,
                        blockers,
                        uncertainties,
                        identity_changes,
                        "directory",
                    )
                continue
            if element.operation_kind == "DELETE":
                if path in source_map:
                    blockers.append(f"delete source path appeared: {path}")
                    continue
                if current is None:
                    if complete:
                        stale_reasons.append(
                            f"delete destination disappeared: {path}"
                        )
                    else:
                        uncertainties.append(
                            f"delete destination not confirmed: {path}"
                        )
                    continue
                if current.kind is EntryKind.SYMLINK:
                    blockers.append(f"delete destination is a symlink: {path}")
                    continue
                if current.kind is not EntryKind.FILE:
                    blockers.append(
                        f"delete destination changed type: {path}"
                    )
                    continue
                current_hash = (
                    current.fingerprint.value
                    if current.fingerprint is not None else ""
                )
                if not current_hash:
                    uncertainties.append(
                        f"delete destination hash unavailable: {path}"
                    )
                elif current_hash != element.destination_hash:
                    stale_reasons.append(
                        f"delete destination content changed: {path}"
                    )
                    hash_changes.append(path)
                    modified.add(path)
                if element.destination_size and (
                    int(current.metadata.size) != int(element.destination_size)
                ):
                    stale_reasons.append(
                        f"delete destination size changed: {path}"
                    )
                    modified.add(path)
                if element.destination_device and element.destination_inode:
                    self._check_identity(
                        TreePhysicalIdentity(
                            element.destination_device,
                            element.destination_inode,
                        ),
                        current,
                        path,
                        blockers,
                        uncertainties,
                        identity_changes,
                        "file",
                    )
                continue
            if element.operation_kind == "REPLACE_MODIFIED":
                if current is None:
                    if complete:
                        stale_reasons.append(
                            f"update destination disappeared: {path}"
                        )
                    else:
                        uncertainties.append(
                            f"update destination not confirmed: {path}"
                        )
                    continue
                if current.kind is EntryKind.SYMLINK:
                    blockers.append(f"update destination is a symlink: {path}")
                    continue
                if current.kind is not EntryKind.FILE:
                    blockers.append(
                        f"update destination changed type: {path}"
                    )
                    continue
                current_hash = (
                    current.fingerprint.value
                    if current.fingerprint is not None else ""
                )
                if not current_hash:
                    uncertainties.append(
                        f"update destination hash unavailable: {path}"
                    )
                elif current_hash != element.destination_hash:
                    stale_reasons.append(
                        f"update destination content changed: {path}"
                    )
                    hash_changes.append(path)
                    modified.add(path)
                if element.destination_device and element.destination_inode:
                    self._check_identity(
                        TreePhysicalIdentity(
                            element.destination_device,
                            element.destination_inode,
                        ),
                        current,
                        path,
                        blockers,
                        uncertainties,
                        identity_changes,
                        "file",
                    )
                continue
            # New files and directories must still be absent.
            if current is not None:
                blockers.append(f"authorized destination path appeared: {path}")
                modified.add(path)
            elif not complete:
                uncertainties.append(
                    f"authorized destination path absence not confirmed: {path}"
                )

    def _check_expected_destination(
        self,
        expectation: TreeDestinationExpectation,
        destination_map: dict,
        dest_scope: dict,
        root_path: str,
        complete: bool,
        blockers: list[str],
        stale_reasons: list[str],
        uncertainties: list[str],
        missing: list[str],
        new: list[str],
        type_changes: list[str],
        hash_changes: list[str],
        identity_changes: list[str],
        modified: set[str],
    ) -> None:
        if expectation.root_state is TreeDestinationRootState.ABSENT:
            if root_path in dest_scope:
                blockers.append("destination tree root appeared")
            else:
                self._check_ancestors(
                    expectation.root_relative_path.value, destination_map,
                    blockers, uncertainties, complete, label="destination",
                )
            return
        if expectation.root_state is TreeDestinationRootState.UNKNOWN:
            blockers.append("destination root state is unknown")
            return
        root_entry = destination_map.get(root_path)
        if root_entry is None:
            if complete:
                blockers.append("expected destination root disappeared")
            else:
                uncertainties.append(
                    "expected destination root could not be confirmed"
                )
            return
        if root_entry.kind is EntryKind.SYMLINK:
            blockers.append("destination tree root became a symlink")
            return
        if root_entry.kind is not EntryKind.DIRECTORY:
            blockers.append("destination tree root is not a directory")
            return
        self._check_ancestors(
            expectation.root_relative_path.value, destination_map,
            blockers, uncertainties, complete, label="destination",
        )
        if expectation.root_identity is not None:
            self._check_identity(
                expectation.root_identity,
                root_entry,
                root_path,
                blockers,
                uncertainties,
                identity_changes,
                "destination root",
            )

        expected_paths = {root_path}
        for directory in expectation.expected_directories:
            path = directory.relative_path.value
            expected_paths.add(path)
            current = destination_map.get(path)
            if current is None:
                if complete:
                    missing.append(path)
                    stale_reasons.append(f"expected directory disappeared: {path}")
                else:
                    uncertainties.append(
                        f"expected directory missing from incomplete inspection: {path}"
                    )
                continue
            if current.kind is EntryKind.SYMLINK:
                type_changes.append(path)
                modified.add(path)
                blockers.append(f"expected directory became a symlink: {path}")
                continue
            if current.kind is not EntryKind.DIRECTORY:
                type_changes.append(path)
                modified.add(path)
                blockers.append(f"expected directory changed type: {path}")
                continue
            if directory.identity is not None:
                self._check_identity(
                    directory.identity, current, path, blockers,
                    uncertainties, identity_changes, "directory",
                )
        for file_entry in expectation.expected_files:
            path = file_entry.relative_path.value
            expected_paths.add(path)
            current = destination_map.get(path)
            if current is None:
                if complete:
                    missing.append(path)
                    stale_reasons.append(f"expected file disappeared: {path}")
                else:
                    uncertainties.append(
                        f"expected file missing from incomplete inspection: {path}"
                    )
                continue
            if current.kind is EntryKind.SYMLINK:
                type_changes.append(path)
                modified.add(path)
                blockers.append(f"expected file became a symlink: {path}")
                continue
            if current.kind is not EntryKind.FILE:
                type_changes.append(path)
                modified.add(path)
                blockers.append(f"expected file changed type: {path}")
                continue
            current_hash = (
                current.fingerprint.value
                if current.fingerprint is not None else ""
            )
            if not current_hash:
                uncertainties.append(f"expected file hash unavailable: {path}")
            elif current_hash != file_entry.sha256:
                hash_changes.append(path)
                modified.add(path)
                stale_reasons.append(f"expected file content changed: {path}")
            if file_entry.identity is not None:
                self._check_identity(
                    file_entry.identity, current, path, blockers,
                    uncertainties, identity_changes, "file",
                )

        if not expectation.allow_extra_entries:
            for path in sorted(set(dest_scope) - expected_paths):
                new.append(path)
                blockers.append(f"unexpected destination entry: {path}")
        if expectation.uncertain_effects:
            uncertainties.append("destination expectation contains uncertain effects")

    @staticmethod
    def _check_identity(
        expected,
        current,
        path: str,
        blockers: list[str],
        uncertainties: list[str],
        identity_changes: list[str],
        label: str,
    ) -> None:
        current_device = int(current.metadata.device)
        current_inode = int(current.metadata.inode)
        if not current_device or not current_inode:
            uncertainties.append(f"{label} identity unavailable in inspection: {path}")
            return
        if (int(expected.device), int(expected.inode)) != (
            current_device, current_inode
        ):
            blockers.append(f"{label} identity changed: {path}")
            if label in {"directory", "destination root"}:
                identity_changes.append(path)

    @staticmethod
    def _check_directory_identity(
        element,
        current,
        identity_changes: list[str],
        blockers: list[str],
        uncertainties: list[str],
    ) -> None:
        if element is None:
            return
        expected_device = int(element.source_device)
        expected_inode = int(element.source_inode)
        current_device = int(current.metadata.device)
        current_inode = int(current.metadata.inode)
        if not expected_device or not expected_inode:
            uncertainties.append(
                f"directory identity unavailable in manifest: {element.relative_path.value}"
            )
            return
        if not current_device or not current_inode:
            uncertainties.append(
                f"directory identity unavailable in inspection: {element.relative_path.value}"
            )
            return
        if (expected_device, expected_inode) != (current_device, current_inode):
            identity_changes.append(element.relative_path.value)

    @staticmethod
    def _result(
        tree: PlannedTreeOperation,
        auth: TreeAuthorization | None,
        state: TreeRevalidationState,
        *,
        source_root_path: str = "",
        destination_root_path: str = "",
        checked_elements: tuple[str, ...] = (),
        modified_elements: tuple[str, ...] = (),
        missing_elements: tuple[str, ...] = (),
        new_entries: tuple[str, ...] = (),
        type_changes: tuple[str, ...] = (),
        hash_changes: tuple[str, ...] = (),
        directory_identity_changes: tuple[str, ...] = (),
        stale_reasons: tuple[str, ...] = (),
        blockers: tuple[str, ...] = (),
        uncertainties: tuple[str, ...] = (),
    ) -> TreeRevalidationResult:
        return TreeRevalidationResult(
            tree_id=tree.tree_id,
            authorization_id=auth.authorization_id if auth is not None else "",
            manifest_digest=auth.manifest_digest if auth is not None else tree.manifest_digest,
            state=state,
            analysis_id=tree.analysis_id,
            reference_id=tree.reference_id,
            source_root_id=tree.source_root_id,
            destination_root_id=tree.destination_root_id,
            source_root_path=source_root_path or (
                auth.source_root_path if auth is not None else ""
            ),
            destination_root_path=destination_root_path or (
                auth.destination_root_path if auth is not None else ""
            ),
            checked_elements=checked_elements,
            modified_elements=modified_elements,
            missing_elements=missing_elements,
            new_entries=new_entries,
            type_changes=type_changes,
            hash_changes=hash_changes,
            directory_identity_changes=directory_identity_changes,
            stale_reasons=stale_reasons,
            blockers=blockers,
            uncertainties=uncertainties,
        )
