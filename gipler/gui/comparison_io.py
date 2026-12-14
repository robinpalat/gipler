"""E/S segura para los paneles editables de la ventana de comparación.

Centraliza las firmas de archivo (para detectar cambios externos) y la
escritura atómica, sin tocar el sistema de almacenamiento general.
"""
from __future__ import annotations

import hashlib
import os
import stat
import tempfile


def file_signature(path: str, *, digest: bool = True) -> tuple | None:
    """Firma estable del archivo (o ``None`` si no existe)."""
    if not path or not os.path.lexists(path):
        return None
    try:
        target = os.path.realpath(path) if os.path.islink(path) else path
        st = os.stat(target)
    except OSError:
        return None
    value: tuple = (st.st_ino, st.st_size, st.st_mtime_ns)
    if digest:
        try:
            with open(target, "rb") as handle:
                hasher = hashlib.sha256()
                for chunk in iter(lambda: handle.read(65536), b""):
                    hasher.update(chunk)
            value += (hasher.hexdigest(),)
        except OSError:
            value += ("",)
    return value


def changed_since(path: str, baseline: tuple | None) -> bool:
    """``True`` si el archivo difiere de la firma registrada."""
    current = file_signature(path)
    if baseline is None:
        return current is not None
    if current is None:
        return True
    if len(baseline) >= 4 and len(current) >= 4:
        return baseline[3] != current[3] or baseline[1] != current[1]
    return baseline[:3] != current[:3]


def atomic_write_text(path: str, text: str) -> tuple | None:
    """Escribe el texto de forma atómica respetando permisos existentes."""
    if not path:
        raise OSError("ruta vacía")
    target = os.path.realpath(path) if os.path.islink(path) else path
    directory = os.path.dirname(os.path.abspath(target)) or "."
    if not os.path.isdir(directory):
        raise OSError(f"no existe el directorio: {directory}")
    mode = None
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode)
    except OSError:
        mode = None
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="",
        dir=directory,
        prefix=".gipler-merge-",
        delete=False,
    )
    temp_path = handle.name
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is None:
            mode = 0o644
        os.chmod(temp_path, mode)
        os.replace(temp_path, target)
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return file_signature(path)
