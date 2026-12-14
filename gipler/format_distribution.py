"""Distribución agregada de archivos físicos por extensión.

Esta capa no escanea, no compara y no decide copias. Sólo agrega los
inventarios físicos que Gipler ya obtuvo: ``WorkspaceInventory`` para el
directorio maestro y los ``scanner.Entry`` de cada referencia.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

NO_EXTENSION_LABEL = "Sin extensión"
NO_EXTENSION_KEY = ""
_DIRECTORY_KINDS = frozenset({"directory", "dir"})


@dataclass(frozen=True)
class ExtensionCount:
    extension: str
    master: int
    reference: int


def normalized_extension(path: str) -> str:
    """Extensión final en minúsculas; vacía para nombres sin extensión.

    Se usa sólo el nombre del archivo, nunca el destino de un symlink.
    Los nombres terminados en punto cuentan como «Sin extensión».
    """
    name = str(path or "").rsplit("/", 1)[-1]
    extension = os.path.splitext(name)[1]
    if not extension or extension == ".":
        return ""
    return extension.casefold()


def _entry_kind(entry) -> str:
    kind = getattr(entry, "kind", None)
    if kind is None:
        kind = getattr(entry, "ftype", "")
    return str(kind or "")


def is_countable(entry) -> bool:
    """Archivo físico contabilizable: nunca directorios ni entradas ausentes."""
    if not getattr(entry, "exists", True):
        return False
    return _entry_kind(entry) not in _DIRECTORY_KINDS


def count_extensions(entries) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in entries:
        if not is_countable(entry):
            continue
        extension = normalized_extension(getattr(entry, "path", ""))
        counts[extension] = counts.get(extension, 0) + 1
    return counts


def _sort_key(extension: str) -> tuple[bool, str, str]:
    return extension == NO_EXTENSION_KEY, extension.casefold(), extension


def display_extension(extension: str) -> str:
    """Presentation label for an extension key."""
    return extension or NO_EXTENSION_LABEL


def build_distribution(master_entries, reference_entries) -> tuple[ExtensionCount, ...]:
    """Une las extensiones de ambos inventarios y conserva las exclusivas."""
    master = count_extensions(master_entries)
    reference = count_extensions(reference_entries)
    extensions = set(master) | set(reference)
    return tuple(
        ExtensionCount(
            extension or NO_EXTENSION_KEY,
            master.get(extension, 0),
            reference.get(extension, 0),
        )
        for extension in sorted(extensions, key=_sort_key)
    )


def distribution_for_analysis(analysis, source_id: str) -> tuple[ExtensionCount, ...]:
    """Agrega los inventarios ya presentes en ``ProfileAnalysis``."""
    master_entries = (*analysis.inventory.included, *analysis.inventory.excluded)
    reference_entries = analysis.reference_inventories.get(source_id, ())
    return build_distribution(master_entries, reference_entries)
