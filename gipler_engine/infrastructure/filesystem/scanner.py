"""Read-only recursive filesystem scanning.

On POSIX platforms with dir_fd support the walk is descriptor-relative: each
directory is opened with O_DIRECTORY|O_NOFOLLOW and children are inspected with
dir_fd-relative system calls. Other platforms use a path-based fallback with
explicitly weaker guarantees.
"""

from __future__ import annotations

import errno
import os
import stat as stat_module
from dataclasses import dataclass

from .normalizer import normalize_relative_path

CANCELLED_ERROR = "CANCELLED"

_HAS_DIR_FD = os.open in getattr(os, "supports_dir_fd", set())
_HAS_SECURE_WALK = (
    _HAS_DIR_FD
    and os.stat in getattr(os, "supports_dir_fd", set())
    and os.readlink in getattr(os, "supports_dir_fd", set())
    and os.scandir in getattr(os, "supports_fd", set())
    and hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
)


@dataclass(frozen=True, slots=True)
class ScanResult:
    entries: tuple[dict, ...] = ()
    errors: tuple[str, ...] = ()
    unstable: tuple[str, ...] = ()
    availability: str = "AVAILABLE"
    cancelled: bool = False
    root_ok: bool = True
    secure: bool = True
    root_path: str = ""
    root_device: int = 0
    root_inode: int = 0

    def __iter__(self):
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)

    def __getitem__(self, index: int) -> dict:
        return self.entries[index]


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


def _error(code: str, location: str, exc: BaseException | None = None,
           source: str = "") -> str:
    place = location or "."
    text = f"{code}:{place}"
    if source:
        text += f":source={source}"
    if exc is not None:
        text += f":{type(exc).__name__}:{exc}"
    return text


def _collision_error(canonical: str, kept: dict, discarded_source: str,
                     discarded_kind: str) -> str:
    return (
        f"PATH_COLLISION:{canonical}:kept={kept.get('source', '')}"
        f":discarded={discarded_source}:kind={discarded_kind}"
    )


def _relative_path(parts: tuple[str, ...]) -> str:
    return normalize_relative_path("/".join(parts))


def _kind_from_mode(mode: int) -> str:
    if stat_module.S_ISLNK(mode):
        return "SYMLINK"
    if stat_module.S_ISDIR(mode):
        return "DIRECTORY"
    if stat_module.S_ISREG(mode):
        return "FILE"
    return ""


def _dir_flags() -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    return flags


def _base_entry(relative_path: str, kind: str) -> dict:
    return {
        "relative_path": relative_path,
        "kind": kind,
        "exists": True,
        "size": 0,
        "mode": 0,
        "mtime": 0.0,
        "link_target": "",
        "observation": "STABLE",
    }


def _apply_stat(entry: dict, st: os.stat_result) -> None:
    entry["size"] = int(st.st_size)
    entry["mode"] = int(stat_module.S_IMODE(st.st_mode))
    entry["mtime"] = float(st.st_mtime)


def _make_entry(relative_path: str, kind: str, source_parent: str,
                source_name: str, parent_stat: os.stat_result | None,
                child_stat: os.stat_result | None,
                observation: str = "STABLE") -> dict:
    entry = _base_entry(relative_path, kind)
    entry["observation"] = observation
    entry["_source_path"] = os.path.join(source_parent, source_name)
    entry["_source_parent"] = source_parent
    entry["_source_name"] = source_name
    if parent_stat is not None:
        entry["_parent_dev"] = int(parent_stat.st_dev)
        entry["_parent_ino"] = int(parent_stat.st_ino)
    if child_stat is not None:
        entry["_expected_dev"] = int(child_stat.st_dev)
        entry["_expected_ino"] = int(child_stat.st_ino)
        if observation == "STABLE":
            _apply_stat(entry, child_stat)
    return entry


def _open_root_fd(root_path: str) -> int:
    if not isinstance(root_path, str) or not root_path:
        raise FileNotFoundError(root_path)
    if not os.path.isabs(root_path):
        raise OSError(errno.EINVAL, "root path must be absolute", root_path)
    normalized = os.path.normpath(root_path)
    parts = [part for part in normalized.split(os.sep) if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise OSError(errno.EINVAL, "root path must not contain '..'", root_path)
    descriptor = os.open(os.sep, _dir_flags())
    try:
        for part in parts:
            child = os.open(part, _dir_flags(), dir_fd=descriptor)
            _close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        _close(descriptor)
        raise


def scan_root(root_path: str, cancellation: object | None = None) -> ScanResult:
    """Scan one configured physical root without following symlinks."""
    if isinstance(root_path, os.PathLike):
        root_path = os.fspath(root_path)
    if _HAS_SECURE_WALK:
        return _scan_posix(root_path, cancellation)
    return _scan_fallback(root_path, cancellation)


def _root_error(root_path: str, exc: BaseException) -> ScanResult:
    if isinstance(exc, FileNotFoundError):
        code = "ROOT_NOT_FOUND"
        availability = "UNAVAILABLE"
    elif isinstance(exc, PermissionError):
        code = "ROOT_INACCESSIBLE"
        availability = "INACCESSIBLE"
    elif isinstance(exc, OSError) and exc.errno in (errno.ELOOP,):
        code = "ROOT_SYMLINK"
        availability = "UNAVAILABLE"
    elif isinstance(exc, OSError) and exc.errno in (errno.ENOTDIR,):
        try:
            root_stat = os.lstat(root_path)
        except OSError:
            root_stat = None
        if root_stat is not None and stat_module.S_ISLNK(root_stat.st_mode):
            code = "ROOT_SYMLINK"
        else:
            code = "ROOT_NOT_DIRECTORY"
        availability = "UNAVAILABLE"
    elif isinstance(exc, OSError) and exc.errno in (errno.EINVAL,):
        code = "ROOT_UNSAFE_PATH"
        availability = "UNAVAILABLE"
    else:
        code = "ROOT_INACCESSIBLE"
        availability = "INACCESSIBLE"
    return ScanResult(
        errors=(_error(code, str(root_path), exc),),
        availability=availability,
        root_ok=False,
        root_path=str(root_path),
    )


def _scan_posix(root_path: str, cancellation: object | None) -> ScanResult:
    try:
        _check_cancel(cancellation)
    except _Cancelled:
        return ScanResult(
            errors=(CANCELLED_ERROR,),
            cancelled=True,
            availability="AVAILABLE",
            root_path=str(root_path),
        )

    try:
        root_fd = _open_root_fd(root_path)
    except BaseException as exc:
        return _root_error(root_path, exc)

    try:
        root_stat = os.fstat(root_fd)
    except OSError as exc:
        _close(root_fd)
        return _root_error(root_path, exc)

    entries: list[dict] = []
    errors: list[str] = []
    seen: dict[str, dict] = {}
    stack: list[tuple[int, tuple[str, ...], tuple[str, ...]]] = [
        (root_fd, (), ())
    ]
    root_ok = True
    cancelled = False
    normalized_root = os.path.normpath(root_path)

    try:
        while stack:
            _check_cancel(cancellation)
            descriptor, actual_parts, canonical_parts = stack.pop()
            source_parent = os.path.join(normalized_root, *actual_parts)
            try:
                parent_stat = os.fstat(descriptor)
                try:
                    with os.scandir(descriptor) as iterator:
                        children = list(iterator)
                except PermissionError as exc:
                    if not actual_parts:
                        root_ok = False
                        errors.append(_error("ROOT_INACCESSIBLE", str(root_path), exc))
                    else:
                        errors.append(_error(
                            "ENUMERATION_ERROR", _relative_path(canonical_parts), exc,
                            source_parent,
                        ))
                    continue
                except OSError as exc:
                    if not actual_parts:
                        root_ok = False
                        errors.append(_error("ROOT_ENUMERATION_ERROR", str(root_path), exc))
                    else:
                        errors.append(_error(
                            "ENUMERATION_ERROR", _relative_path(canonical_parts), exc,
                            source_parent,
                        ))
                    continue

                children.sort(key=lambda item: item.name)
                for child in children:
                    _check_cancel(cancellation)
                    name = child.name
                    try:
                        relative_path = _relative_path((*canonical_parts, name))
                    except ValueError as exc:
                        errors.append(_error(
                            "INVALID_PATH", "/".join((*canonical_parts, name)), exc,
                            os.path.join(source_parent, name),
                        ))
                        continue
                    source_path = os.path.join(source_parent, name)

                    try:
                        child_stat = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                    except OSError as exc:
                        errors.append(_error("METADATA_ERROR", relative_path, exc, source_path))
                        try:
                            target = os.readlink(name, dir_fd=descriptor)
                        except OSError:
                            continue
                        seen[relative_path] = {"source": source_path, "kind": "SYMLINK"}
                        entry = _make_entry(
                            relative_path, "SYMLINK", source_parent, name,
                            parent_stat, None, "ERROR",
                        )
                        entry["link_target"] = target
                        entries.append(entry)
                        continue

                    kind = _kind_from_mode(child_stat.st_mode)
                    if not kind:
                        errors.append(_error("UNSUPPORTED_ENTRY", relative_path, source=source_path))
                        continue
                    if relative_path in seen:
                        kept = seen[relative_path]
                        errors.append(_collision_error(
                            relative_path, kept, source_path, kind,
                        ))
                        if kind == "DIRECTORY":
                            errors.append(
                                f"SUBTREE_OMITTED:{relative_path}:source={source_path}"
                            )
                        continue
                    seen[relative_path] = {"source": source_path, "kind": kind}

                    entry = _make_entry(
                        relative_path, kind, source_parent, name,
                        parent_stat, child_stat,
                    )
                    if kind == "SYMLINK":
                        try:
                            target = os.readlink(name, dir_fd=descriptor)
                            check_stat = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                            if (int(check_stat.st_dev), int(check_stat.st_ino)) != (
                                int(child_stat.st_dev), int(child_stat.st_ino)
                            ):
                                raise OSError("symlink identity changed during readlink")
                        except OSError as exc:
                            errors.append(_error(
                                "SYMLINK_TARGET_ERROR", relative_path, exc, source_path,
                            ))
                            entry["observation"] = "ERROR"
                        else:
                            entry["link_target"] = target
                    elif kind == "DIRECTORY":
                        try:
                            child_fd = os.open(name, _dir_flags(), dir_fd=descriptor)
                        except OSError as exc:
                            errors.append(_error(
                                "ENUMERATION_ERROR", relative_path, exc, source_path,
                            ))
                            entry["observation"] = "ERROR"
                        else:
                            try:
                                child_fd_stat = os.fstat(child_fd)
                                if (
                                    not stat_module.S_ISDIR(child_fd_stat.st_mode)
                                    or (int(child_fd_stat.st_dev), int(child_fd_stat.st_ino))
                                    != (int(child_stat.st_dev), int(child_stat.st_ino))
                                ):
                                    errors.append(_error(
                                        "ENUMERATION_ERROR", relative_path,
                                        OSError("directory identity changed during open"),
                                        source_path,
                                    ))
                                    entry["observation"] = "ERROR"
                                    _close(child_fd)
                                else:
                                    stack.append((
                                        child_fd,
                                        (*actual_parts, name),
                                        (*canonical_parts, name),
                                    ))
                            except OSError as exc:
                                errors.append(_error(
                                    "ENUMERATION_ERROR", relative_path, exc, source_path,
                                ))
                                entry["observation"] = "ERROR"
                                _close(child_fd)
                    entries.append(entry)
            finally:
                _close(descriptor)
    except _Cancelled:
        cancelled = True
        errors.append(CANCELLED_ERROR)
    finally:
        for descriptor, _actual, _canonical in stack:
            _close(descriptor)

    if not cancelled and root_ok:
        try:
            check_fd = _open_root_fd(normalized_root)
        except BaseException as exc:
            root_ok = False
            errors.append(_error("ROOT_CHANGED", str(root_path), exc))
        else:
            try:
                check_stat = os.fstat(check_fd)
                if (int(check_stat.st_dev), int(check_stat.st_ino)) != (
                    int(root_stat.st_dev), int(root_stat.st_ino)
                ):
                    root_ok = False
                    errors.append(_error("ROOT_CHANGED", str(root_path)))
            finally:
                _close(check_fd)

    if not root_ok:
        availability = "INACCESSIBLE" if any(
            "ROOT_INACCESSIBLE" in error or "ROOT_ENUMERATION_ERROR" in error
            for error in errors
        ) else "UNAVAILABLE"
    elif cancelled or errors:
        availability = "PARTIALLY_READABLE"
    else:
        availability = "AVAILABLE"

    return ScanResult(
        entries=tuple(entries),
        errors=tuple(errors),
        availability=availability,
        cancelled=cancelled,
        root_ok=root_ok,
        secure=True,
        root_path=normalized_root,
        root_device=int(root_stat.st_dev) if root_stat is not None else 0,
        root_inode=int(root_stat.st_ino) if root_stat is not None else 0,
    )


def _scan_fallback(root_path: str, cancellation: object | None) -> ScanResult:
    """Path-based fallback with explicitly weaker TOCTOU guarantees."""
    try:
        _check_cancel(cancellation)
    except _Cancelled:
        return ScanResult(
            errors=(CANCELLED_ERROR,),
            cancelled=True,
            availability="AVAILABLE",
            secure=False,
            root_path=str(root_path),
        )

    if not isinstance(root_path, str) or not root_path:
        return ScanResult(
            errors=(_error("ROOT_NOT_FOUND", str(root_path)),),
            availability="UNAVAILABLE",
            root_ok=False,
            secure=False,
            root_path=str(root_path),
        )

    try:
        root_stat = os.lstat(root_path)
    except FileNotFoundError as exc:
        return ScanResult(
            errors=(_error("ROOT_NOT_FOUND", root_path, exc),),
            availability="UNAVAILABLE",
            root_ok=False,
            secure=False,
            root_path=str(root_path),
        )
    except PermissionError as exc:
        return ScanResult(
            errors=(_error("ROOT_INACCESSIBLE", root_path, exc),),
            availability="INACCESSIBLE",
            root_ok=False,
            secure=False,
            root_path=str(root_path),
        )
    except OSError as exc:
        return ScanResult(
            errors=(_error("ROOT_INACCESSIBLE", root_path, exc),),
            availability="INACCESSIBLE",
            root_ok=False,
            secure=False,
            root_path=str(root_path),
        )

    if stat_module.S_ISLNK(root_stat.st_mode):
        return ScanResult(
            errors=(_error("ROOT_SYMLINK", root_path),),
            availability="UNAVAILABLE",
            root_ok=False,
            secure=False,
            root_path=str(root_path),
        )
    if not stat_module.S_ISDIR(root_stat.st_mode):
        return ScanResult(
            errors=(_error("ROOT_NOT_DIRECTORY", root_path),),
            availability="UNAVAILABLE",
            root_ok=False,
            secure=False,
            root_path=str(root_path),
        )

    entries: list[dict] = []
    errors: list[str] = []
    seen: dict[str, dict] = {}
    stack: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [(root_path, (), ())]
    root_ok = True
    cancelled = False

    try:
        while stack:
            _check_cancel(cancellation)
            directory, actual_parts, canonical_parts = stack.pop()
            source_parent = os.path.join(root_path, *actual_parts)
            try:
                directory_stat = os.lstat(directory)
            except OSError as exc:
                errors.append(_error(
                    "ENUMERATION_ERROR", _relative_path(canonical_parts), exc,
                    source_parent,
                ))
                continue
            if stat_module.S_ISLNK(directory_stat.st_mode) or not stat_module.S_ISDIR(directory_stat.st_mode):
                errors.append(_error(
                    "ENUMERATION_ERROR", _relative_path(canonical_parts),
                    OSError("directory changed type"), source_parent,
                ))
                continue

            try:
                with os.scandir(directory) as iterator:
                    children = list(iterator)
            except PermissionError as exc:
                if not actual_parts:
                    root_ok = False
                    errors.append(_error("ROOT_INACCESSIBLE", root_path, exc))
                else:
                    errors.append(_error(
                        "ENUMERATION_ERROR", _relative_path(canonical_parts), exc,
                        source_parent,
                    ))
                continue
            except OSError as exc:
                if not actual_parts:
                    root_ok = False
                    errors.append(_error("ROOT_ENUMERATION_ERROR", root_path, exc))
                else:
                    errors.append(_error(
                        "ENUMERATION_ERROR", _relative_path(canonical_parts), exc,
                        source_parent,
                    ))
                continue

            children.sort(key=lambda item: item.name)
            child_directories: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []
            for child in children:
                _check_cancel(cancellation)
                try:
                    relative_path = _relative_path((*canonical_parts, child.name))
                except ValueError as exc:
                    errors.append(_error(
                        "INVALID_PATH", "/".join((*canonical_parts, child.name)), exc,
                        os.path.join(source_parent, child.name),
                    ))
                    continue
                full_path = os.path.join(directory, child.name)
                if relative_path in seen:
                    kept = seen[relative_path]
                    try:
                        child_kind = _kind_from_mode(child.stat(follow_symlinks=False).st_mode)
                    except OSError:
                        child_kind = ""
                    errors.append(_collision_error(
                        relative_path, kept, full_path, child_kind,
                    ))
                    if child_kind == "DIRECTORY":
                        errors.append(f"SUBTREE_OMITTED:{relative_path}:source={full_path}")
                    continue

                try:
                    child_stat = child.stat(follow_symlinks=False)
                except OSError as exc:
                    errors.append(_error("METADATA_ERROR", relative_path, exc, full_path))
                    try:
                        target = os.readlink(full_path)
                    except OSError:
                        continue
                    entry = _make_entry(
                        relative_path, "SYMLINK", source_parent, child.name,
                        directory_stat, None, "ERROR",
                    )
                    entry["link_target"] = target
                    entries.append(entry)
                    seen[relative_path] = {"source": full_path, "kind": "SYMLINK"}
                    continue

                kind = _kind_from_mode(child_stat.st_mode)
                if not kind:
                    errors.append(_error("UNSUPPORTED_ENTRY", relative_path, source=full_path))
                    continue
                seen[relative_path] = {"source": full_path, "kind": kind}
                entry = _make_entry(
                    relative_path, kind, source_parent, child.name,
                    directory_stat, child_stat,
                )
                if kind == "SYMLINK":
                    try:
                        target = os.readlink(full_path)
                    except OSError as exc:
                        errors.append(_error(
                            "SYMLINK_TARGET_ERROR", relative_path, exc, full_path,
                        ))
                        entry["observation"] = "ERROR"
                    else:
                        entry["link_target"] = target
                elif kind == "DIRECTORY":
                    child_directories.append((
                        full_path, (*actual_parts, child.name), (*canonical_parts, child.name),
                    ))
                entries.append(entry)

            for child_directory in reversed(child_directories):
                stack.append(child_directory)
    except _Cancelled:
        cancelled = True
        errors.append(CANCELLED_ERROR)

    if not cancelled and root_ok:
        try:
            current = os.lstat(root_path)
        except OSError as exc:
            root_ok = False
            errors.append(_error("ROOT_CHANGED", root_path, exc))
        else:
            if (
                stat_module.S_ISLNK(current.st_mode)
                or not stat_module.S_ISDIR(current.st_mode)
                or (int(current.st_dev), int(current.st_ino)) != (
                    int(root_stat.st_dev), int(root_stat.st_ino)
                )
            ):
                root_ok = False
                errors.append(_error("ROOT_CHANGED", root_path))

    if not root_ok:
        availability = "INACCESSIBLE" if any(
            "ROOT_INACCESSIBLE" in error or "ROOT_ENUMERATION_ERROR" in error
            for error in errors
        ) else "UNAVAILABLE"
    elif cancelled or errors:
        availability = "PARTIALLY_READABLE"
    else:
        availability = "AVAILABLE"

    return ScanResult(
        entries=tuple(entries),
        errors=tuple(errors),
        availability=availability,
        cancelled=cancelled,
        root_ok=root_ok,
        secure=False,
        root_path=os.path.normpath(root_path),
        root_device=int(root_stat.st_dev),
        root_inode=int(root_stat.st_ino),
    )
