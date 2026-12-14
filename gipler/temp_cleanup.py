"""Recuperación conservadora de temporales de copia abandonados.

La recuperación sólo se aplica a temporales que tienen un marcador de
propiedad válido, identidad verificable y lock libre. No publica, no
restaura destinos y no elimina archivos cuyo origen no pueda demostrarse.
"""
from __future__ import annotations

import json
import os
import re
import stat as stat_module
from dataclasses import dataclass

try:
    import fcntl
except ImportError:  # pragma: no cover - plataformas sin flock POSIX
    fcntl = None

from .copy_engine import _temp_marker_name

_TEMP_NAME_RE = re.compile(r"^\.gipler-tmp-(\d+)-([0-9a-f]{32})$")
_MARKER_NAME_RE = re.compile(r"^\.gipler-tmp-owner-([0-9a-f]{32})\.json$")


@dataclass(frozen=True)
class CleanupReport:
    """Resultado conservador de una pasada de recuperación."""

    recovered: tuple[str, ...] = ()
    active: tuple[str, ...] = ()
    foreign: tuple[str, ...] = ()
    invalid_markers: tuple[str, ...] = ()
    ambiguous: tuple[str, ...] = ()
    errors: tuple[tuple[str, str], ...] = ()


def _read_marker(
    directory_fd: int, marker_name: str
) -> tuple[dict | None, tuple[int, int] | None]:
    fd = -1
    try:
        fd = os.open(
            marker_name,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=directory_fd,
        )
        stat_data = os.fstat(fd)
        if not stat_module.S_ISREG(stat_data.st_mode):
            return None, None
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks).decode("utf-8"))
        if not isinstance(payload, dict):
            return None, None
        return payload, (stat_data.st_dev, stat_data.st_ino)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _valid_marker(
    marker: dict,
    token: str,
    temp_name: str,
) -> bool:
    if marker.get("version") != 1:
        return False
    if marker.get("token") != token:
        return False
    if marker.get("temp") != temp_name:
        return False
    if not isinstance(marker.get("device"), int):
        return False
    if not isinstance(marker.get("inode"), int):
        return False
    return True


def _remove_candidate(
    directory_fd: int,
    temp_name: str,
    marker_name: str,
    token: str,
) -> tuple[str, str, str]:
    marker, marker_identity = _read_marker(directory_fd, marker_name)
    if marker is None or marker_identity is None:
        return "invalid", marker_name, "marcador ilegible o inválido"
    if not _valid_marker(marker, token, temp_name):
        return "invalid", marker_name, "marcador incoherente"

    temp_fd = -1
    try:
        try:
            temp_fd = os.open(
                temp_name,
                os.O_RDONLY | os.O_NOFOLLOW,
                dir_fd=directory_fd,
            )
        except FileNotFoundError:
            return "ambiguous", marker_name, "temporal ausente"
        except OSError:
            return "foreign", temp_name, "temporal no abrible sin symlinks"
        temp_stat = os.fstat(temp_fd)
        if not stat_module.S_ISREG(temp_stat.st_mode):
            return "foreign", temp_name, "temporal no regular"
        if temp_stat.st_nlink != 1:
            return "ambiguous", temp_name, "temporal con múltiples hard links"
        if (
            marker.get("device") != temp_stat.st_dev
            or marker.get("inode") != temp_stat.st_ino
        ):
            return "invalid", marker_name, "identidad del temporal no coincide"
        if fcntl is None:
            return "active", temp_name, "lock no disponible"
        try:
            fcntl.flock(temp_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "active", temp_name, "lock del temporal ocupado"

        current_marker, current_marker_identity = _read_marker(
            directory_fd, marker_name
        )
        if current_marker is None or current_marker_identity is None:
            return "ambiguous", marker_name, "marcador desapareció"
        if (
            current_marker != marker
            or current_marker_identity != marker_identity
        ):
            return "ambiguous", marker_name, "marcador sustituido"
        try:
            current_marker_stat = os.stat(
                marker_name, dir_fd=directory_fd, follow_symlinks=False
            )
        except OSError:
            return "ambiguous", marker_name, "marcador desapareció"
        if (
            not stat_module.S_ISREG(current_marker_stat.st_mode)
            or (current_marker_stat.st_dev, current_marker_stat.st_ino)
            != marker_identity
        ):
            return "ambiguous", marker_name, "marcador sustituido"
        try:
            current_temp = os.stat(
                temp_name, dir_fd=directory_fd, follow_symlinks=False
            )
        except OSError:
            return "ambiguous", temp_name, "temporal desapareció"
        if (current_temp.st_dev, current_temp.st_ino) != (
            temp_stat.st_dev,
            temp_stat.st_ino,
        ):
            return "ambiguous", temp_name, "temporal sustituido"
        try:
            os.unlink(temp_name, dir_fd=directory_fd)
        except OSError as exc:
            return "error", temp_name, str(exc)
        current_marker, current_marker_identity = _read_marker(
            directory_fd, marker_name
        )
        if current_marker is None or current_marker_identity is None:
            return "recovered", temp_name, "marcador no verificable; no se eliminó"
        if (
            current_marker != marker
            or current_marker_identity != marker_identity
        ):
            return "recovered", temp_name, "marcador sustituido; no se eliminó"
        try:
            current_marker_stat = os.stat(
                marker_name, dir_fd=directory_fd, follow_symlinks=False
            )
        except OSError as exc:
            return "recovered", temp_name, f"marcador no verificable: {exc}"
        if (
            not stat_module.S_ISREG(current_marker_stat.st_mode)
            or (current_marker_stat.st_dev, current_marker_stat.st_ino)
            != marker_identity
        ):
            return "recovered", temp_name, "marcador sustituido; no se eliminó"
        try:
            os.unlink(marker_name, dir_fd=directory_fd)
        except OSError as exc:
            return "recovered", temp_name, f"marcador no eliminado: {exc}"
        return "recovered", temp_name, ""
    finally:
        if temp_fd >= 0:
            try:
                os.close(temp_fd)
            except OSError:
                pass


def cleanup_orphan_temporaries(directory: str) -> CleanupReport:
    """Recupera temporales abandonados demostrables en un directorio.

    No recorre subdirectorios y no modifica destinos. Cualquier caso dudoso
    se conserva y se informa en el resultado.
    """
    directory_fd = -1
    try:
        directory_fd = os.open(
            directory,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
        )
    except OSError as exc:
        return CleanupReport(errors=(("", str(exc)),))
    try:
        try:
            names = list(os.listdir(directory_fd))
        except OSError as exc:
            return CleanupReport(errors=(("", str(exc)),))

        temp_names: dict[str, str] = {}
        marker_names: dict[str, str] = {}
        foreign: list[str] = []
        for name in names:
            temp_match = _TEMP_NAME_RE.fullmatch(name)
            if temp_match is not None:
                temp_names[name] = temp_match.group(2)
                continue
            marker_match = _MARKER_NAME_RE.fullmatch(name)
            if marker_match is not None:
                marker_names[marker_match.group(1)] = name
                continue
            if name.startswith(".gipler-tmp-"):
                foreign.append(name)

        recovered: list[str] = []
        active: list[str] = []
        invalid: list[str] = []
        ambiguous: list[str] = []
        errors: list[tuple[str, str]] = []
        processed_markers: set[str] = set()

        for temp_name, token in sorted(temp_names.items()):
            marker_name = _temp_marker_name(token)
            if marker_name not in names:
                foreign.append(temp_name)
                continue
            processed_markers.add(marker_name)
            category, name, detail = _remove_candidate(
                directory_fd, temp_name, marker_name, token
            )
            if category == "recovered":
                recovered.append(name)
                if detail:
                    errors.append((name, detail))
            elif category == "active":
                active.append(name)
            elif category == "foreign":
                foreign.append(name)
            elif category == "invalid":
                invalid.append(name)
            elif category == "ambiguous":
                ambiguous.append(name)
            else:
                errors.append((name, detail))

        for token, marker_name in sorted(marker_names.items()):
            if marker_name in processed_markers:
                continue
            marker, _identity = _read_marker(directory_fd, marker_name)
            marker_temp = marker.get("temp") if marker is not None else None
            if (
                marker is None
                or not isinstance(marker_temp, str)
                or _TEMP_NAME_RE.fullmatch(marker_temp) is None
                or not _valid_marker(marker, token, marker_temp)
            ):
                invalid.append(marker_name)
            else:
                ambiguous.append(marker_name)

        return CleanupReport(
            recovered=tuple(sorted(recovered)),
            active=tuple(sorted(active)),
            foreign=tuple(sorted(set(foreign))),
            invalid_markers=tuple(sorted(set(invalid))),
            ambiguous=tuple(sorted(set(ambiguous))),
            errors=tuple(sorted(errors)),
        )
    finally:
        try:
            os.close(directory_fd)
        except OSError:
            pass
