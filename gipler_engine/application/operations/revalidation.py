"""Physical preconditions checked immediately before publication."""
from __future__ import annotations

import os
import stat

from ...contracts.dto import HashRequest
from ...contracts.errors import Blocked, StaleRevision
from ...domain.operations.plan import PlannedOperation, PlanState
from ...domain.shared.paths import RelativePath


class OperationRevalidationService:
    """Checks source/destination evidence without following symlinks."""

    def __init__(self, inventory: object = None, hasher: object = None) -> None:
        self.inventory = inventory
        self.hasher = hasher

    def revalidate(self, operation: PlannedOperation, source_root: str,
                   destination_root: str, plan: object | None = None) -> None:
        if plan is not None and getattr(plan, "state", None) is PlanState.STALE:
            raise StaleRevision("operation plan is stale")
        source = self._safe_path(source_root, operation.relative_path)
        destination = self._safe_path(destination_root, operation.relative_path)
        self._require_directory(source_root, "source root")
        self._require_directory(destination_root, "destination root")
        self._require_components(source_root, operation.relative_path, "source")
        self._require_components(
            destination_root,
            operation.relative_path,
            "destination",
            allow_missing=operation.precondition.create_parent_directories,
        )

        source_stat = self._lstat(source, "source")
        if stat.S_ISLNK(source_stat.st_mode) or not stat.S_ISREG(source_stat.st_mode):
            raise Blocked("source is not a regular file")
        source_hash = self._hash(source, "source")
        if source_hash != operation.precondition.source_hash:
            raise StaleRevision("source content changed")

        if operation.precondition.destination_absent:
            if os.path.lexists(destination):
                raise Blocked("destination is no longer absent")
        else:
            destination_stat = self._lstat(destination, "destination")
            if stat.S_ISLNK(destination_stat.st_mode) or not stat.S_ISREG(destination_stat.st_mode):
                raise Blocked("destination is not the expected regular file")
            if self._hash(destination, "destination") != operation.precondition.destination_hash:
                raise StaleRevision("destination content changed")

    @staticmethod
    def _safe_path(root: str, relative: RelativePath) -> str:
        value = relative.value
        if value.startswith("/") or ".." in value.split("/"):
            raise Blocked("relative path escapes its root")
        return os.path.join(os.path.abspath(root), *value.split("/"))

    @staticmethod
    def _require_directory(path: str, label: str) -> None:
        absolute = os.path.abspath(path)
        current = os.sep
        for part in absolute.strip(os.sep).split(os.sep):
            current = os.path.join(current, part)
            try:
                st = os.lstat(current)
            except OSError as exc:
                raise Blocked(f"{label} unavailable: {exc}") from exc
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise Blocked(f"{label} is not a safe directory chain")

    @staticmethod
    def _require_components(
        root: str, relative: RelativePath, label: str,
        *, allow_missing: bool = False,
    ) -> None:
        current = os.path.abspath(root)
        parts = relative.value.split("/")
        for part in parts[:-1]:
            current = os.path.join(current, part)
            try:
                st = os.lstat(current)
            except FileNotFoundError as exc:
                if allow_missing:
                    return
                raise Blocked(f"{label} parent unavailable: {exc}") from exc
            except OSError as exc:
                raise Blocked(f"{label} parent unavailable: {exc}") from exc
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise Blocked(f"{label} parent is not a safe directory")

    @staticmethod
    def _lstat(path: str, label: str):
        try:
            return os.lstat(path)
        except OSError as exc:
            raise Blocked(f"{label} unavailable: {exc}") from exc

    def _hash(self, path: str, label: str) -> str:
        if self.hasher is None:
            raise Blocked("content hasher is unavailable")
        result = self.hasher.fingerprint(HashRequest(
            path=path, algorithm="sha256"
        ))
        if result.error or not result.value:
            raise Blocked(f"{label} fingerprint unavailable: {result.error}")
        return result.value
