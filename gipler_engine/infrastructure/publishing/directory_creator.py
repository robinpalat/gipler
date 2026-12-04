"""Safe creation and cleanup of destination parent directories."""
from __future__ import annotations

import os
import stat
import threading

from ...contracts.directory_creation import (
    DirectoryCleanupReport,
    DirectoryCreationError,
    DirectoryPreparation,
    DirectoryRecord,
)
from ...contracts.errors import OperationCancelled


class SafeDirectoryCreator:
    """Create missing destination parents component by component.

    Directories are created with mode 0o755 subject to the process umask.
    No chmod is performed. Existing directories are never removed here.
    """

    def __init__(
        self,
        *,
        lock: threading.RLock | None = None,
        mode: int = 0o755,
    ) -> None:
        self._lock = lock or threading.RLock()
        self._mode = int(mode)

    @staticmethod
    def _check_cancel(cancellation: object | None) -> None:
        if cancellation is not None and bool(
            getattr(cancellation, "cancelled", False)
        ):
            raise OperationCancelled("directory preparation cancelled")

    @staticmethod
    def _parts(relative_path: str) -> tuple[str, ...]:
        text = str(relative_path or "").strip()
        if not text or text.startswith("/") or "\x00" in text:
            raise ValueError("relative path is required")
        parts = tuple(part for part in text.split("/") if part not in ("", "."))
        if not parts or any(part == ".." for part in parts):
            raise ValueError("relative path is invalid")
        return parts

    @staticmethod
    def _identity(st: os.stat_result) -> dict:
        return {
            "device": int(st.st_dev),
            "inode": int(st.st_ino),
            "mode": int(st.st_mode),
        }

    def prepare(
        self,
        root: str,
        relative_path: str,
        *,
        cancellation: object | None = None,
    ) -> DirectoryPreparation:
        try:
            parts = self._parts(relative_path)
        except ValueError as exc:
            raise DirectoryCreationError(
                DirectoryPreparation(str(root), str(relative_path), "", {}),
                str(exc),
            ) from exc
        parent_parts = parts[:-1]
        root = os.path.abspath(root)
        created: list[DirectoryRecord] = []
        preexisting: list[str] = []
        preparation = DirectoryPreparation(
            root=root,
            relative_path=str(relative_path),
            parent_path=root,
            parent_identity={},
            created=(),
            preexisting=(),
        )
        fds: list[int] = []
        try:
            self._check_cancel(cancellation)
            root_fd = os.open(
                root,
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0),
            )
            fds.append(root_fd)
            parent_fd = root_fd
            current_path = root
            for order, part in enumerate(parent_parts, start=1):
                self._check_cancel(cancellation)
                child_path = os.path.join(current_path, part)
                created_here = False
                try:
                    try:
                        child_fd = os.open(
                            part,
                            os.O_RDONLY
                            | getattr(os, "O_DIRECTORY", 0)
                            | getattr(os, "O_NOFOLLOW", 0),
                            dir_fd=parent_fd,
                        )
                        preexisting.append(child_path)
                    except FileNotFoundError:
                        try:
                            os.mkdir(part, self._mode, dir_fd=parent_fd)
                            created_here = True
                        except FileExistsError:
                            pass
                        try:
                            child_fd = os.open(
                                part,
                                os.O_RDONLY
                                | getattr(os, "O_DIRECTORY", 0)
                                | getattr(os, "O_NOFOLLOW", 0),
                                dir_fd=parent_fd,
                            )
                        except OSError:
                            if created_here:
                                self._record_created_path(
                                    child_path,
                                    "/".join(parts[:order]),
                                    order,
                                    created,
                                )
                            raise
                        if not created_here:
                            preexisting.append(child_path)
                    st = os.fstat(child_fd)
                    if created_here:
                        created.append(DirectoryRecord(
                            relative_path="/".join(parts[:order]),
                            absolute_path=child_path,
                            device=int(st.st_dev),
                            inode=int(st.st_ino),
                            mode=int(st.st_mode),
                            order=order,
                        ))
                except OSError as exc:
                    raise DirectoryCreationError(
                        replacement_preparation(
                            preparation,
                            created=tuple(created),
                            preexisting=tuple(preexisting),
                            parent_path=current_path,
                        ),
                        f"destination parent is not safe: {exc}",
                    ) from exc
                fds.append(child_fd)
                parent_fd = child_fd
                current_path = child_path

            parent_stat = os.fstat(parent_fd)
            preparation = replacement_preparation(
                preparation,
                created=tuple(created),
                preexisting=tuple(preexisting),
                parent_path=current_path,
                parent_identity=self._identity(parent_stat),
            )
            return preparation
        except DirectoryCreationError:
            raise
        except OperationCancelled:
            raise DirectoryCreationError(
                replacement_preparation(
                    preparation,
                    created=tuple(created),
                    preexisting=tuple(preexisting),
                ),
                "directory preparation cancelled",
                cancelled=True,
            )
        except OSError as exc:
            raise DirectoryCreationError(
                replacement_preparation(
                    preparation,
                    created=tuple(created),
                    preexisting=tuple(preexisting),
                ),
                f"destination root is not usable: {exc}",
            ) from exc
        finally:
            for fd in reversed(fds):
                try:
                    os.close(fd)
                except OSError:
                    pass

    @staticmethod
    def _record_created_path(
        path: str, relative_path: str, order: int,
        created: list[DirectoryRecord],
    ) -> None:
        try:
            st = os.lstat(path)
        except OSError:
            return
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return
        created.append(DirectoryRecord(
            relative_path=relative_path,
            absolute_path=path,
            device=int(st.st_dev),
            inode=int(st.st_ino),
            mode=int(st.st_mode),
            order=order,
        ))

    def prepare_directory(
        self,
        root: str,
        relative_path: str,
        *,
        cancellation: object | None = None,
        expected_identities: dict[str, tuple[int, int]] | None = None,
    ) -> DirectoryPreparation:
        """Create exactly one terminal directory, never its ancestors.

        The target must be absent. Missing ancestors are blocking conditions:
        callers creating a tree must create parents first in manifest order.
        """
        try:
            parts = self._parts(relative_path)
        except ValueError as exc:
            raise DirectoryCreationError(
                DirectoryPreparation(str(root), str(relative_path), "", {}),
                str(exc), code="INVALID_PATH",
            ) from exc
        root = os.path.abspath(root)
        preparation = DirectoryPreparation(
            root=root,
            relative_path=str(relative_path),
            parent_path=root,
            parent_identity={},
            created=(),
            preexisting=(),
        )
        fds: list[int] = []
        preexisting: list[str] = []
        created: list[DirectoryRecord] = []
        try:
            self._check_cancel(cancellation)
            flags = (
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            parent_fd = os.open(root, flags)
            fds.append(parent_fd)
            current_path = root
            for part in parts[:-1]:
                self._check_cancel(cancellation)
                child_path = os.path.join(current_path, part)
                try:
                    child_fd = os.open(part, flags, dir_fd=parent_fd)
                except FileNotFoundError as exc:
                    raise DirectoryCreationError(
                        replacement_preparation(
                            preparation,
                            created=tuple(created),
                            preexisting=tuple(preexisting),
                            parent_path=current_path,
                        ),
                        f"directory ancestor is missing: {part}",
                        code="MISSING_ANCESTOR",
                    ) from exc
                except OSError as exc:
                    raise DirectoryCreationError(
                        replacement_preparation(
                            preparation,
                            created=tuple(created),
                            preexisting=tuple(preexisting),
                            parent_path=current_path,
                        ),
                        f"directory ancestor is not safe: {part}: {exc}",
                        code="UNSAFE_ANCESTOR",
                    ) from exc
                relative_ancestor = "/".join(parts[:len(preexisting) + 1])
                if expected_identities is not None and relative_ancestor in expected_identities:
                    expected_device, expected_inode = expected_identities[relative_ancestor]
                    actual = os.fstat(child_fd)
                    if (int(actual.st_dev), int(actual.st_ino)) != (
                        int(expected_device), int(expected_inode)
                    ):
                        os.close(child_fd)
                        raise DirectoryCreationError(
                            replacement_preparation(
                                preparation,
                                created=tuple(created),
                                preexisting=tuple(preexisting),
                                parent_path=current_path,
                            ),
                            f"directory ancestor identity changed: {relative_ancestor}",
                            code="IDENTITY_CHANGED",
                        )
                preexisting.append(child_path)
                fds.append(child_fd)
                parent_fd = child_fd
                current_path = child_path
            target_name = parts[-1]
            target_path = os.path.join(current_path, target_name)
            try:
                existing_fd = os.open(target_name, flags, dir_fd=parent_fd)
            except FileNotFoundError:
                existing_fd = None
            except OSError as exc:
                raise DirectoryCreationError(
                    replacement_preparation(
                        preparation,
                        created=tuple(created),
                        preexisting=tuple(preexisting),
                        parent_path=current_path,
                    ),
                    f"terminal directory is not safe: {exc}",
                    code="UNSAFE_TARGET",
                ) from exc
            if existing_fd is not None:
                os.close(existing_fd)
                raise DirectoryCreationError(
                    replacement_preparation(
                        preparation,
                        created=tuple(created),
                        preexisting=tuple(preexisting),
                        parent_path=current_path,
                    ),
                    "terminal directory already exists",
                    code="EXISTS",
                )
            self._check_cancel(cancellation)
            try:
                os.mkdir(target_name, self._mode, dir_fd=parent_fd)
            except FileExistsError as exc:
                raise DirectoryCreationError(
                    replacement_preparation(
                        preparation,
                        created=tuple(created),
                        preexisting=tuple(preexisting),
                        parent_path=current_path,
                    ),
                    "terminal directory appeared during creation",
                    code="EXISTS",
                ) from exc
            except OSError as exc:
                raise DirectoryCreationError(
                    replacement_preparation(
                        preparation,
                        created=tuple(created),
                        preexisting=tuple(preexisting),
                        parent_path=current_path,
                    ),
                    f"terminal directory creation failed: {exc}",
                    code="FAILED",
                ) from exc
            try:
                target_fd = os.open(target_name, flags, dir_fd=parent_fd)
                target_stat = os.fstat(target_fd)
                fds.append(target_fd)
                if not stat.S_ISDIR(target_stat.st_mode):
                    raise DirectoryCreationError(
                        replacement_preparation(
                            preparation,
                            created=tuple(created),
                            preexisting=tuple(preexisting),
                            parent_path=current_path,
                        ),
                        "created terminal directory changed type",
                        code="UNSAFE_TARGET",
                    )
                created.append(DirectoryRecord(
                    relative_path=relative_path,
                    absolute_path=target_path,
                    device=int(target_stat.st_dev),
                    inode=int(target_stat.st_ino),
                    mode=int(target_stat.st_mode),
                    order=1,
                ))
            except DirectoryCreationError:
                raise
            except OSError as exc:
                raise DirectoryCreationError(
                    replacement_preparation(
                        preparation,
                        created=tuple(created),
                        preexisting=tuple(preexisting),
                        parent_path=current_path,
                    ),
                    f"created terminal directory could not be verified: {exc}",
                    code="FAILED",
                ) from exc
            self._check_cancel(cancellation)
            parent_stat = os.fstat(parent_fd)
            return replacement_preparation(
                preparation,
                created=tuple(created),
                preexisting=tuple(preexisting),
                parent_path=current_path,
                parent_identity=self._identity(parent_stat),
            )
        except DirectoryCreationError:
            raise
        except OperationCancelled:
            raise DirectoryCreationError(
                replacement_preparation(
                    preparation,
                    created=tuple(created),
                    preexisting=tuple(preexisting),
                ),
                "directory creation cancelled",
                cancelled=True,
                code="CANCELLED",
            )
        except OSError as exc:
            raise DirectoryCreationError(
                replacement_preparation(
                    preparation,
                    created=tuple(created),
                    preexisting=tuple(preexisting),
                ),
                f"directory root is not usable: {exc}",
                code="UNSAFE_ROOT",
            ) from exc
        finally:
            for fd in reversed(fds):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def cleanup(
        self,
        preparation: DirectoryPreparation,
        *,
        in_use=None,
        cancellation: object | None = None,
    ) -> DirectoryCleanupReport:
        """Remove only this preparation's empty, identity-matching dirs.

        ``in_use`` must be provided and return True if another active operation
        could use a directory. If it is absent, cleanup is intentionally not
        attempted.
        """
        if in_use is None:
            return DirectoryCleanupReport(
                safe=False,
                remaining=tuple(item.absolute_path for item in preparation.created),
                message="concurrency check is unavailable",
            )
        removed: list[str] = []
        remaining: list[str] = []
        with self._lock:
            for record in reversed(preparation.created):
                try:
                    self._check_cancel(cancellation)
                except OperationCancelled as exc:
                    remaining.extend(
                        item.absolute_path
                        for item in preparation.created
                        if item.absolute_path not in removed
                    )
                    return DirectoryCleanupReport(
                        safe=False,
                        removed=tuple(removed),
                        remaining=tuple(dict.fromkeys(remaining)),
                        message=str(exc),
                    )
                try:
                    other_user = bool(in_use(record.absolute_path))
                except Exception:
                    remaining.append(record.absolute_path)
                    continue
                if other_user:
                    remaining.append(record.absolute_path)
                    continue
                try:
                    st = os.lstat(record.absolute_path)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    remaining.append(record.absolute_path)
                    continue
                if (
                    stat.S_ISLNK(st.st_mode)
                    or not stat.S_ISDIR(st.st_mode)
                    or int(st.st_dev) != record.device
                    or int(st.st_ino) != record.inode
                ):
                    remaining.append(record.absolute_path)
                    continue
                try:
                    os.rmdir(record.absolute_path)
                except OSError:
                    remaining.append(record.absolute_path)
                    continue
                removed.append(record.absolute_path)
        return DirectoryCleanupReport(
            safe=not remaining,
            removed=tuple(removed),
            remaining=tuple(remaining),
        )


def replacement_preparation(
    preparation: DirectoryPreparation,
    *,
    created: tuple[DirectoryRecord, ...] | None = None,
    preexisting: tuple[str, ...] | None = None,
    parent_path: str | None = None,
    parent_identity: dict | None = None,
) -> DirectoryPreparation:
    return DirectoryPreparation(
        root=preparation.root,
        relative_path=preparation.relative_path,
        parent_path=preparation.parent_path if parent_path is None else parent_path,
        parent_identity=(
            preparation.parent_identity
            if parent_identity is None else parent_identity
        ),
        created=preparation.created if created is None else created,
        preexisting=(
            preparation.preexisting if preexisting is None else preexisting
        ),
    )
