"""OS-level exclusive locks for durable tree destinations."""
from __future__ import annotations

import errno
import hashlib
import os
import stat
import threading

from ...contracts.errors import Conflict, Unavailable
from ...contracts.tree_durable import normalize_destination_path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


class DestinationFileLock:
    """A live OS file lock; the file is never deleted by this object."""

    def __init__(self, locker: "LocalDestinationFileLocker", path: str,
                 descriptor: int, normalized_path: str) -> None:
        self._locker = locker
        self.path = path
        self.descriptor = descriptor
        self.normalized_path = normalized_path
        self._released = False
        self._lock = threading.RLock()

    @property
    def released(self) -> bool:
        with self._lock:
            return self._released

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
            descriptor = self.descriptor
            try:
                LocalDestinationFileLocker._unlock_descriptor(descriptor)
            finally:
                try:
                    os.close(descriptor)
                finally:
                    self._locker._forget(self.normalized_path)


class LocalDestinationFileLocker:
    """Exclusive per-destination lock using flock or msvcrt locking.

    The lock file lives in application data, not under the destination root.
    It is intentionally never unlinked, avoiding inode-replacement races.
    """

    def __init__(self, lock_directory: str) -> None:
        self.lock_directory = os.path.abspath(os.path.expanduser(lock_directory))
        self._lock = threading.RLock()
        self._held: set[str] = set()
        self._prepare_directory()

    def _prepare_directory(self) -> None:
        try:
            os.makedirs(self.lock_directory, mode=0o700, exist_ok=True)
            info = os.lstat(self.lock_directory)
        except OSError as exc:
            raise Unavailable(
                f"destination lock directory is unavailable: {exc}"
            ) from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise Unavailable(
                "destination lock directory must be a real directory"
            )

    def lock_path_for(self, normalized_destination: str) -> str:
        key = hashlib.sha256(
            normalized_destination.encode("utf-8")
        ).hexdigest()
        return os.path.join(self.lock_directory, f"{key}.lock")

    def acquire(self, destination_path: str) -> DestinationFileLock:
        normalized = normalize_destination_path(destination_path)
        path = self.lock_path_for(normalized)
        with self._lock:
            if normalized in self._held:
                raise Conflict(
                    "destination is already locked by this process: "
                    f"{normalized}"
                )
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        try:
            descriptor = os.open(path, flags, 0o600)
        except OSError as exc:
            raise Unavailable(
                f"destination lock file cannot be opened safely: {exc}"
            ) from exc
        try:
            self._lock_descriptor(descriptor)
        except BaseException:
            try:
                os.close(descriptor)
            except OSError:
                pass
            raise
        with self._lock:
            self._held.add(normalized)
        return DestinationFileLock(self, path, descriptor, normalized)

    @staticmethod
    def _lock_descriptor(descriptor: int) -> None:
        if fcntl is not None:
            try:
                fcntl.flock(
                    descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB
                )
            except OSError as exc:
                if exc.errno in {
                    errno.EACCES,
                    errno.EAGAIN,
                    getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
                }:
                    raise Conflict(
                        "destination is locked by another process"
                    ) from exc
                raise Unavailable(
                    f"destination OS lock failed: {exc}"
                ) from exc
            return
        if msvcrt is not None:  # pragma: no cover - Windows only
            try:
                if os.fstat(descriptor).st_size == 0:
                    os.write(descriptor, b"\0")
                    os.fsync(descriptor)
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise Conflict(
                    "destination is locked by another process"
                ) from exc
            return
        raise Unavailable(
            "no supported OS file locking primitive is available"
        )

    @staticmethod
    def _unlock_descriptor(descriptor: int) -> None:
        if fcntl is not None:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            except OSError:
                pass
            return
        if msvcrt is not None:  # pragma: no cover - Windows only
            try:
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            except OSError:
                pass

    def _forget(self, normalized_destination: str) -> None:
        with self._lock:
            self._held.discard(normalized_destination)
