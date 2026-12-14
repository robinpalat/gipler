"""Read-only physical observations for reconciliation diagnostics."""
from __future__ import annotations

import errno
import hashlib
import os
import stat

from ...contracts.dto import (
    PhysicalIdentityDTO,
    PhysicalObservationDTO,
    PhysicalObservationSetDTO,
)

_READ_SIZE = 1024 * 1024
_TEMP_PREFIX = ".gipler-publish-"
_TEMP_SUFFIX = ".tmp"


def _identity(st: os.stat_result) -> PhysicalIdentityDTO:
    return PhysicalIdentityDTO(
        device=int(st.st_dev),
        inode=int(st.st_ino),
        mode=int(st.st_mode),
        size=int(st.st_size),
        mtime_ns=int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
        ctime_ns=int(getattr(st, "st_ctime_ns", int(st.st_ctime * 1_000_000_000))),
        nlink=int(st.st_nlink),
    )


def _signature(st: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        int(st.st_dev),
        int(st.st_ino),
        int(st.st_mode),
        int(st.st_size),
        int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
        int(getattr(st, "st_ctime_ns", int(st.st_ctime * 1_000_000_000))),
    )


def _observation(role: str, path: str, status: str, *,
                 kind: str = "", sha256: str = "",
                 identity: PhysicalIdentityDTO | None = None,
                 error: str = "") -> PhysicalObservationDTO:
    return PhysicalObservationDTO(
        role=role,
        path=path,
        status=status,
        kind=kind,
        sha256=sha256,
        identity=identity,
        error=error,
    )


def _open_no_follow(path: str) -> int:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    if hasattr(os, "O_NOATIME"):
        flags |= os.O_NOATIME
    return os.open(path, flags)


def _hash_regular(path: str, role: str) -> tuple[str, PhysicalIdentityDTO | None, str, str]:
    try:
        fd = _open_no_follow(path)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return "", None, "SYMLINK", "symlink was not followed"
        return "", None, "ACCESS_ERROR", f"{type(exc).__name__}: {exc}"
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            return "", _identity(before), "OBSERVED", ""
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, _READ_SIZE)
            if not chunk:
                break
            digest.update(chunk)
        after = os.fstat(fd)
        identity = _identity(after)
        if _signature(before) != _signature(after):
            return "", identity, "UNSTABLE", "file changed during hashing"
        return digest.hexdigest(), identity, "OBSERVED", ""
    except OSError as exc:
        return "", None, "ACCESS_ERROR", f"{type(exc).__name__}: {exc}"
    finally:
        os.close(fd)


def _kind(st: os.stat_result) -> str:
    if stat.S_ISREG(st.st_mode):
        return "FILE"
    if stat.S_ISDIR(st.st_mode):
        return "DIRECTORY"
    if stat.S_ISLNK(st.st_mode):
        return "SYMLINK"
    return "OTHER"


def _safe_components(path: str, *, include_last: bool) -> str:
    absolute = os.path.abspath(path)
    parts = [part for part in absolute.strip(os.sep).split(os.sep) if part]
    if not include_last and parts:
        parts = parts[:-1]
    current = os.sep
    for part in parts:
        current = os.path.join(current, part)
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return "ABSENT"
        except OSError as exc:
            return f"ERROR:{type(exc).__name__}: {exc}"
        if stat.S_ISLNK(st.st_mode):
            return "SYMLINK"
        if not stat.S_ISDIR(st.st_mode):
            return "NOT_DIRECTORY"
    return "OK"


def _safe_path(root: str, relative_path: str, role: str) -> tuple[str, PhysicalObservationDTO | None]:
    if not root:
        return "", _observation(
            role, "", "UNKNOWN",
            error=f"{role} root was not supplied",
        )
    if not relative_path or relative_path.startswith("/") or "\x00" in relative_path:
        return "", _observation(
            role, "", "UNSAFE_PATH", error="relative path is not safe",
        )
    parts = relative_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "", _observation(
            role, "", "UNSAFE_PATH", error="relative path contains unsafe components",
        )
    root_absolute = os.path.abspath(root)
    root_state = _safe_components(root_absolute, include_last=True)
    if root_state != "OK":
        status = "UNSAFE_PATH" if root_state in {"SYMLINK", "NOT_DIRECTORY"} else "UNKNOWN"
        return "", _observation(
            role, root_absolute, status,
            error=(
                "root is not a safe directory chain"
                if root_state == "SYMLINK"
                else f"root is unavailable: {root_state}"
            ),
        )
    current = root_absolute
    for part in parts[:-1]:
        current = os.path.join(current, part)
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return "", _observation(
                role, current, "ABSENT", error="parent directory is absent",
            )
        except OSError as exc:
            return "", _observation(
                role, current, "ACCESS_ERROR",
                error=f"{type(exc).__name__}: {exc}",
            )
        if stat.S_ISLNK(st.st_mode):
            return "", _observation(
                role, current, "UNSAFE_PATH",
                error="symlink in parent chain was not followed",
            )
        if not stat.S_ISDIR(st.st_mode):
            return "", _observation(
                role, current, "UNSAFE_PATH",
                error="parent path is not a directory",
            )
    return os.path.join(root_absolute, *parts), None


def _observe_path(root: str, relative_path: str, role: str) -> PhysicalObservationDTO:
    path, problem = _safe_path(root, relative_path, role)
    if problem is not None:
        return problem
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return _observation(role, path, "ABSENT")
    except OSError as exc:
        return _observation(
            role, path, "ACCESS_ERROR", error=f"{type(exc).__name__}: {exc}"
        )
    kind = _kind(st)
    identity = _identity(st)
    if kind == "SYMLINK":
        return _observation(
            role, path, "SYMLINK", kind=kind, identity=identity,
            error="symlink was not followed",
        )
    if kind != "FILE":
        return _observation(role, path, "OBSERVED", kind=kind, identity=identity)
    sha256, hashed_identity, status, error = _hash_regular(path, role)
    return _observation(
        role, path, status, kind=kind, sha256=sha256,
        identity=hashed_identity or identity, error=error,
    )


def _list_temporaries(reference_root: str, relative_path: str) -> tuple[PhysicalObservationDTO, ...]:
    if not reference_root or not relative_path:
        return ()
    destination_path, problem = _safe_path(
        reference_root, relative_path, "destination"
    )
    if problem is not None:
        return ()
    parent = os.path.dirname(destination_path)
    try:
        entries = sorted(os.scandir(parent), key=lambda item: item.name)
    except OSError:
        return ()
    found: list[PhysicalObservationDTO] = []
    for entry in entries:
        if not (
            entry.name.startswith(_TEMP_PREFIX)
            and entry.name.endswith(_TEMP_SUFFIX)
        ):
            continue
        try:
            st = os.lstat(entry.path)
        except OSError as exc:
            found.append(_observation(
                "temporary", entry.path, "ACCESS_ERROR",
                error=f"{type(exc).__name__}: {exc}",
            ))
            continue
        kind = _kind(st)
        identity = _identity(st)
        if kind == "SYMLINK":
            found.append(_observation(
                "temporary", entry.path, "SYMLINK", kind=kind,
                identity=identity, error="symlink was not followed",
            ))
        elif kind == "FILE":
            sha256, hashed_identity, status, error = _hash_regular(entry.path, "temporary")
            found.append(_observation(
                "temporary", entry.path, status, kind=kind, sha256=sha256,
                identity=hashed_identity or identity, error=error,
            ))
        else:
            found.append(_observation(
                "temporary", entry.path, "OBSERVED", kind=kind, identity=identity,
            ))
    return tuple(found)


class LocalReconciliationObserver:
    """Observe physical paths with lstat/O_NOFOLLOW and no writes."""

    def observe(
        self,
        master_root: str,
        reference_root: str,
        relative_path: str,
    ) -> PhysicalObservationSetDTO:
        source = _observe_path(master_root, relative_path, "source")
        destination = _observe_path(reference_root, relative_path, "destination")
        temporaries = _list_temporaries(reference_root, relative_path)
        complete = destination.status not in {
            "SYMLINK", "UNSAFE_PATH", "ACCESS_ERROR", "UNSTABLE", "UNKNOWN",
        }
        error = "" if complete else (destination.error or destination.status)
        return PhysicalObservationSetDTO(
            source=source,
            destination=destination,
            temporaries=temporaries,
            complete=complete,
            error=error,
        )
