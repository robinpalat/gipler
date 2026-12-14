"""Application-level leases coordinating PSR acceptance and configuration mutations."""
from __future__ import annotations

import threading

from ..contracts.errors import Conflict, Unavailable


class WorkspaceLease:
    """A single-use lease token managed by ``WorkspaceOperationLeases``."""

    def __init__(
        self,
        manager: "WorkspaceOperationLeases",
        kind: str,
        workspace_id: str,
        reference_id: str = "",
    ) -> None:
        self._manager = manager
        self._kind = kind
        self.workspace_id = workspace_id
        self.reference_id = reference_id
        self._released = False
        self._release_lock = threading.Lock()

    def release(self) -> None:
        with self._release_lock:
            if self._released:
                raise RuntimeError("lease has already been released")
            self._released = True
        self._manager._release(self)

    def __enter__(self) -> "WorkspaceLease":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


class WorkspaceOperationLeases:
    """Atomic in-process leases for PSR acceptance and workspace mutations.

    The lock is held only for admission/release. It is never held during
    filesystem capture, hashing, SQLite work or other task execution.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._accepting = True
        self._shared_workspaces: dict[str, int] = {}
        self._exclusive_workspaces: set[str] = set()
        self._acceptance_references: set[tuple[str, str]] = set()

    def close_admissions(self) -> None:
        with self._lock:
            self._accepting = False

    def acquire_acceptance(
        self, workspace_id: str, reference_id: str
    ) -> WorkspaceLease:
        workspace_id = str(workspace_id)
        reference_id = str(reference_id)
        key = (workspace_id, reference_id)
        with self._lock:
            if not self._accepting:
                raise Unavailable("engine is shutting down")
            if workspace_id in self._exclusive_workspaces:
                raise Conflict(
                    "workspace configuration mutation is active for "
                    f"{workspace_id}"
                )
            if key in self._acceptance_references:
                raise Conflict(
                    "PSR acceptance already active for "
                    f"{workspace_id}/{reference_id}"
                )
            self._shared_workspaces[workspace_id] = (
                self._shared_workspaces.get(workspace_id, 0) + 1
            )
            self._acceptance_references.add(key)
            return WorkspaceLease(
                self, "acceptance", workspace_id, reference_id
            )

    def acquire_workspace_exclusive(self, workspace_id: str) -> WorkspaceLease:
        workspace_id = str(workspace_id)
        with self._lock:
            if not self._accepting:
                raise Unavailable("engine is shutting down")
            if self._shared_workspaces.get(workspace_id, 0):
                raise Conflict(
                    "a PSR acceptance is active for workspace "
                    f"{workspace_id}"
                )
            if workspace_id in self._exclusive_workspaces:
                raise Conflict(
                    f"workspace mutation already active for {workspace_id}"
                )
            self._exclusive_workspaces.add(workspace_id)
            return WorkspaceLease(self, "workspace", workspace_id)

    def _release(self, lease: WorkspaceLease) -> None:
        with self._lock:
            if lease._kind == "acceptance":
                key = (lease.workspace_id, lease.reference_id)
                if key not in self._acceptance_references:
                    raise RuntimeError("acceptance lease is not held")
                self._acceptance_references.remove(key)
                count = self._shared_workspaces.get(lease.workspace_id, 0)
                if count <= 1:
                    self._shared_workspaces.pop(lease.workspace_id, None)
                else:
                    self._shared_workspaces[lease.workspace_id] = count - 1
                return
            if lease._kind == "workspace":
                if lease.workspace_id not in self._exclusive_workspaces:
                    raise RuntimeError("workspace lease is not held")
                self._exclusive_workspaces.remove(lease.workspace_id)
                return
            raise RuntimeError(f"unknown lease kind: {lease._kind}")
