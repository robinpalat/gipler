"""Canonical OS lock manager for durable authority (B2).

Two-phase discipline (B2.1 contract §7.5):

* phase 0: ``anchor``/``workspace`` keys, ascending;
* phase 1: ``object`` keys, ascending, only after phase 0.

Locks are advisory ``flock`` locks on persistent lock files named by a hash of
the canonical key. Shared locks use ``LOCK_SH``; exclusive locks use ``LOCK_EX``.
Acquisition is non-blocking and fails closed with a conflict. Dynamic expansion
keeps anchors and re-acquires the object phase, or restarts completely when a new
anchor appears.
"""
from __future__ import annotations

import errno
import hashlib
import os
import stat
import threading

from ..contracts.errors import Conflict, Unavailable

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

SHARED = "SHARED"
EXCLUSIVE = "EXCLUSIVE"

PHASE_ANCHOR = 0
PHASE_OBJECT = 1


class LockSpec:
    """A single canonical lock requirement."""

    __slots__ = ("key", "mode", "phase")

    def __init__(self, key: str, mode: str, phase: int) -> None:
        if not key:
            raise ValueError("lock key is required")
        if mode not in (SHARED, EXCLUSIVE):
            raise ValueError(f"invalid lock mode: {mode}")
        if phase not in (PHASE_ANCHOR, PHASE_OBJECT):
            raise ValueError(f"invalid lock phase: {phase}")
        self.key = key
        self.mode = mode
        self.phase = phase

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"LockSpec({self.key!r}, {self.mode!r}, {self.phase})"

    @property
    def order(self) -> tuple[int, str]:
        return (self.phase, self.key)


def _normalize(specs: "list[LockSpec] | tuple[LockSpec, ...]") -> list[LockSpec]:
    merged: dict[str, LockSpec] = {}
    for spec in specs:
        existing = merged.get(spec.key)
        if existing is None:
            merged[spec.key] = LockSpec(spec.key, spec.mode, spec.phase)
        else:
            if existing.phase != spec.phase:
                raise ValueError(
                    f"lock key {spec.key!r} appears in two phases"
                )
            if spec.mode == EXCLUSIVE or existing.mode == EXCLUSIVE:
                merged[spec.key] = LockSpec(
                    spec.key, EXCLUSIVE, spec.phase
                )
    return sorted(merged.values(), key=lambda item: item.order)


class LockSet:
    """A held set of OS locks with dynamic expansion support."""

    def __init__(self, manager: "AuthorityLockManager",
                 specs: list[LockSpec]) -> None:
        self._manager = manager
        self._specs = specs
        self._fds: dict[str, int] = {}
        self._modes: dict[str, str] = {}
        self._order: list[str] = []
        self._released = False

    @property
    def released(self) -> bool:
        return self._released

    @property
    def held_keys(self) -> tuple[str, ...]:
        return tuple(self._order)

    @property
    def acquisition_order(self) -> tuple[tuple[int, str], ...]:
        by_key = {spec.key: spec.order for spec in self._specs}
        return tuple(by_key[key] for key in self._order)

    def _acquire_one(self, spec: LockSpec) -> int:
        return self._manager._open_and_lock(spec)

    def _release_keys(self, keys: list[str]) -> None:
        for key in reversed(keys):
            fd = self._fds.pop(key, None)
            self._modes.pop(key, None)
            if fd is not None:
                self._manager._unlock_close(fd)
        self._order = [key for key in self._order if key in self._fds]

    def extend(self, extra: "list[LockSpec] | tuple[LockSpec, ...]") -> bool:
        """Expand the held set. Returns True when a full restart occurred."""
        if self._released:
            raise RuntimeError("lock set already released")
        desired = _normalize([*self._specs, *extra])
        held = set(self._fds)
        new_anchor = any(
            spec.phase == PHASE_ANCHOR and spec.key not in held
            for spec in desired
        )
        if new_anchor:
            self._release_keys(list(self._order))
            self._specs = desired
            self._acquire_all()
            return True
        # Only objects changed: release the object phase, keep anchors, then
        # re-acquire the complete object phase in ascending order.
        object_keys = [
            key for key in self._order
            if self._modes.get(key) is not None
            and self._phase_of(key) == PHASE_OBJECT
        ]
        self._release_keys(object_keys)
        self._specs = desired
        for spec in desired:
            if spec.phase == PHASE_OBJECT and spec.key not in self._fds:
                self._fds[spec.key] = self._acquire_one(spec)
                self._modes[spec.key] = spec.mode
                self._order.append(spec.key)
        return False

    def _phase_of(self, key: str) -> int:
        for spec in self._specs:
            if spec.key == key:
                return spec.phase
        raise KeyError(key)

    def _acquire_all(self) -> None:
        acquired: list[str] = []
        try:
            for spec in self._specs:
                fd = self._acquire_one(spec)
                self._fds[spec.key] = fd
                self._modes[spec.key] = spec.mode
                acquired.append(spec.key)
                self._order.append(spec.key)
        except BaseException:
            self._release_keys(acquired)
            raise

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._release_keys(list(self._order))


class AuthorityLockManager:
    """Two-phase advisory lock manager rooted at an installation lock dir."""

    def __init__(self, lock_directory: str) -> None:
        self.lock_directory = os.path.abspath(os.path.expanduser(lock_directory))
        self._guard = threading.RLock()
        self._prepare_directory()

    def _prepare_directory(self) -> None:
        try:
            os.makedirs(self.lock_directory, mode=0o700, exist_ok=True)
            info = os.lstat(self.lock_directory)
        except OSError as exc:
            raise Unavailable(
                f"authority lock directory is unavailable: {exc}"
            ) from exc
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise Unavailable(
                "authority lock directory must be a real directory"
            )

    def lock_path_for(self, key: str) -> str:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return os.path.join(self.lock_directory, f"{digest}.lock")

    def _open_and_lock(self, spec: LockSpec) -> int:
        path = self.lock_path_for(spec.key)
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        with self._guard:
            try:
                fd = os.open(path, flags, 0o600)
            except OSError as exc:
                raise Unavailable(
                    f"lock file cannot be opened safely: {exc}"
                ) from exc
        try:
            self._lock_fd(fd, spec.mode)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        return fd

    @staticmethod
    def _lock_fd(fd: int, mode: str) -> None:
        if fcntl is not None:
            operation = (
                fcntl.LOCK_EX if mode == EXCLUSIVE else fcntl.LOCK_SH
            ) | fcntl.LOCK_NB
            try:
                fcntl.flock(fd, operation)
            except OSError as exc:
                if exc.errno in {
                    errno.EACCES,
                    errno.EAGAIN,
                    getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
                }:
                    raise Conflict("resource lock is held by another process") from exc
                raise Unavailable(f"OS lock failed: {exc}") from exc
            return
        if msvcrt is not None:  # pragma: no cover - Windows only
            if mode != EXCLUSIVE:
                raise Unavailable(
                    "shared OS locks are not supported on this platform"
                )
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                    os.fsync(fd)
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise Conflict("resource lock is held by another process") from exc
            return
        raise Unavailable("no supported OS locking primitive is available")

    @staticmethod
    def _unlock_close(fd: int) -> None:
        try:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            elif msvcrt is not None:  # pragma: no cover - Windows only
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def acquire(self, specs: "list[LockSpec] | tuple[LockSpec, ...]") -> LockSet:
        normalized = _normalize(specs)
        lock_set = LockSet(self, normalized)
        lock_set._acquire_all()
        return lock_set
