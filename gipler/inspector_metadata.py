"""Metadata extraction and textual presentation shared by Inspector and TUI.

This module deliberately depends only on the Python standard library. Callers
that need translated labels inject a translator; the TUI and GUI both use the
same implementation.
"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
from typing import Callable


META_LABELS = {
    "exists": "Existe",
    "availability": "Disponibilidad",
    "kind": "Tipo",
    "size": "Tamaño",
    "mode": "Permisos",
    "executable": "Ejecutable",
    "mtime": "Modificado",
    "link_target": "Apunta a",
    "sha256": "SHA-256",
    "hash_state": "Hash",
}

_AVAILABILITY_LABELS = {
    "missing": "No existe",
    "no_location": "Sin ubicación",
    "no_destination": "Sin destino",
}

_HASH_STATE_LABELS = {
    "available": "Disponible",
    "unreadable": "No se pudo leer",
}


def metadata_for_path(path: str) -> dict:
    """Return the neutral metadata schema for one filesystem path."""
    if not path or not os.path.lexists(path):
        return {"exists": False, "availability": "missing"}
    st = os.lstat(path)
    kind = "symlink" if os.path.islink(path) else ("dir" if os.path.isdir(path) else "file")
    meta = {
        "exists": True,
        "kind": kind,
        "size": int(st.st_size),
        "mode": st.st_mode & 0o777,
        "executable": bool(st.st_mode & 0o111),
        "mtime": float(st.st_mtime),
    }
    if kind == "symlink":
        meta["link_target"] = os.readlink(path)
    elif kind == "file":
        digest = hashlib.sha256()
        try:
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            meta["sha256"] = digest.hexdigest()
            meta["hash_state"] = "available"
        except OSError:
            meta["hash_state"] = "unreadable"
    return meta


def format_metadata(
    meta: dict,
    translate: Callable[[str], str] | None = None,
) -> str:
    """Render a neutral metadata mapping using the caller's translator."""
    text = translate or (lambda source: source)
    labels = META_LABELS
    availability = {
        key: text(label) for key, label in _AVAILABILITY_LABELS.items()
    }
    lines = []
    for key, value in (meta or {}).items():
        if key == "exists":
            value = text("sí") if value else text("no")
        elif key == "executable":
            value = text("sí") if value else text("no")
        elif key == "mode":
            value = f"{int(value):03o}"
        elif key == "mtime":
            try:
                value = datetime.fromtimestamp(float(value)).strftime(
                    "%d/%m/%Y %H:%M:%S"
                )
            except (OSError, OverflowError, ValueError, TypeError):
                pass
        elif key == "availability":
            value = availability.get(str(value), str(value))
        elif key == "hash_state":
            value = {
                key: text(label) for key, label in _HASH_STATE_LABELS.items()
            }.get(str(value), str(value))
        lines.append(f"{text(labels.get(key, key))}: {value}")
    return "\n".join(lines)
