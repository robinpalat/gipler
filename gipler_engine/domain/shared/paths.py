"""Canonical relative paths and contextual entry identities."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from .ids import ReferenceId, RootId
from .errors import InvalidPath


def normalize_relative_path(value: str) -> str:
    """Normalize a relative POSIX path without resolving '..'."""
    if not isinstance(value, str) or not value:
        raise InvalidPath("relative path must be a non-empty string")
    if value.startswith("/") or value.startswith("\\"):
        raise InvalidPath("relative path must not be absolute")
    normalized = unicodedata.normalize("NFC", value)
    parts: list[str] = []
    for part in normalized.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise InvalidPath("relative path must not contain '..'")
        parts.append(part)
    if not parts:
        raise InvalidPath("relative path must not be empty")
    return "/".join(parts)


@dataclass(frozen=True, slots=True)
class RelativePath:
    value: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", normalize_relative_path(self.value))

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class EntryRef:
    root_id: RootId
    relative_path: RelativePath


@dataclass(frozen=True, slots=True)
class ReferenceEntryKey:
    reference_id: ReferenceId
    relative_path: RelativePath
