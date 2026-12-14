"""Read-only SHA-256 content hashing with descriptor identity checks."""

from __future__ import annotations

import errno
import hashlib
import os
import stat as stat_module

from ...contracts.dto import HashRequest, HashResultDTO

_READ_SIZE = 1024 * 1024
_HAS_DIR_FD = os.open in getattr(os, "supports_dir_fd", set())
_HAS_NOFOLLOW = hasattr(os, "O_NOFOLLOW")
_HAS_DIRECTORY = hasattr(os, "O_DIRECTORY")
_HAS_CLOEXEC = hasattr(os, "O_CLOEXEC")


class _Cancelled(Exception):
    pass


def _check_cancel(cancellation: object | None) -> None:
    if cancellation is not None and bool(getattr(cancellation, "cancelled", False)):
        raise _Cancelled


def _close(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def _read_flags() -> int:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if _HAS_NOFOLLOW:
        flags |= os.O_NOFOLLOW
    if _HAS_CLOEXEC:
        flags |= os.O_CLOEXEC
    return flags


def _signature(st: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        int(st.st_dev),
        int(st.st_ino),
        int(st.st_mode),
        int(st.st_size),
        int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
        int(getattr(st, "st_ctime_ns", int(st.st_ctime * 1_000_000_000))),
    )


def _identity_matches(st: os.stat_result, expected_dev: int | None,
                      expected_ino: int | None) -> bool:
    if expected_dev is not None and int(st.st_dev) != int(expected_dev):
        return False
    if expected_ino is not None and int(st.st_ino) != int(expected_ino):
        return False
    return True


class LocalContentHasher:
    """ContentHasher implementation using descriptor-based local reads.

    On POSIX systems supporting dir_fd, the parent directory is opened and the
    target is opened relative to that descriptor with O_NOFOLLOW. The descriptor
    is verified with fstat before and after reading. On platforms without these
    primitives, the path fallback still checks identity with fstat but cannot
    provide the same parent-directory race guarantees.
    """

    def fingerprint(self, request: HashRequest) -> HashResultDTO:
        algorithm = (request.algorithm or "sha256").lower()
        if algorithm != "sha256":
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error=f"UNSUPPORTED_ALGORITHM:{algorithm}",
            )
        try:
            if _HAS_DIR_FD and _HAS_DIRECTORY and request.parent_path and request.name:
                return self._fingerprint_at(request, algorithm)
            return self._fingerprint_path(request, algorithm)
        except _Cancelled:
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error="CANCELLED",
            )
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                error = "SYMLINK_NOT_HASHED"
            elif exc.errno in (errno.ENOTDIR, errno.EISDIR):
                error = "NOT_REGULAR_FILE"
            else:
                error = f"READ_ERROR:{type(exc).__name__}:{exc}"
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error=error,
            )

    def _fingerprint_at(self, request: HashRequest, algorithm: str) -> HashResultDTO:
        if (
            not request.name
            or request.name in (".", "..")
            or os.sep in request.name
            or (os.altsep is not None and os.altsep in request.name)
        ):
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error="INVALID_FILE_NAME",
            )
        parent_flags = os.O_RDONLY | os.O_DIRECTORY
        if _HAS_NOFOLLOW:
            parent_flags |= os.O_NOFOLLOW
        if _HAS_CLOEXEC:
            parent_flags |= os.O_CLOEXEC
        parent_fd = os.open(request.parent_path, parent_flags)
        try:
            parent_stat = os.fstat(parent_fd)
            if not stat_module.S_ISDIR(parent_stat.st_mode):
                return HashResultDTO(
                    path=request.path,
                    algorithm=algorithm,
                    error="PARENT_NOT_DIRECTORY",
                )
            if not _identity_matches(
                parent_stat, request.expected_parent_dev, request.expected_parent_ino
            ):
                return HashResultDTO(
                    path=request.path,
                    algorithm=algorithm,
                    error="PARENT_IDENTITY_MISMATCH",
                )
            file_fd = os.open(request.name, _read_flags(), dir_fd=parent_fd)
            try:
                return self._fingerprint_fd(file_fd, request, algorithm)
            finally:
                _close(file_fd)
        finally:
            _close(parent_fd)

    def _fingerprint_path(self, request: HashRequest, algorithm: str) -> HashResultDTO:
        file_stat = os.lstat(request.path)
        if stat_module.S_ISLNK(file_stat.st_mode):
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error="SYMLINK_NOT_HASHED",
            )
        if not stat_module.S_ISREG(file_stat.st_mode):
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error="NOT_REGULAR_FILE",
            )
        file_fd = os.open(request.path, _read_flags())
        try:
            return self._fingerprint_fd(file_fd, request, algorithm)
        finally:
            _close(file_fd)

    def _fingerprint_fd(self, file_fd: int, request: HashRequest,
                        algorithm: str) -> HashResultDTO:
        before = os.fstat(file_fd)
        if not stat_module.S_ISREG(before.st_mode):
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error="NOT_REGULAR_FILE",
            )
        if not _identity_matches(before, request.expected_dev, request.expected_ino):
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error="FILE_IDENTITY_MISMATCH",
            )

        digest = hashlib.sha256()
        while True:
            _check_cancel(request.cancellation)
            chunk = os.read(file_fd, _READ_SIZE)
            if not chunk:
                break
            digest.update(chunk)

        after = os.fstat(file_fd)
        if _signature(before) != _signature(after):
            return HashResultDTO(
                path=request.path,
                algorithm=algorithm,
                error="UNSTABLE_READ",
            )
        return HashResultDTO(
            path=request.path,
            algorithm=algorithm,
            value=digest.hexdigest(),
            size=int(after.st_size),
            mode=int(stat_module.S_IMODE(after.st_mode)),
            mtime=float(after.st_mtime),
        )
