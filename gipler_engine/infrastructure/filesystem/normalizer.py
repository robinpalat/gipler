"""Local relative-path normalization helpers; no domain import."""

from __future__ import annotations

import unicodedata


def normalize_path(path: str) -> str:
    """Compatibility helper for simple path presentation."""
    return path.replace("\\", "/").strip("/")


def normalize_relative_path(path: str) -> str:
    """Normalize a capture-relative POSIX path to NFC without resolving '..'."""
    if not isinstance(path, str) or not path:
        raise ValueError("relative path must be a non-empty string")
    if path.startswith("/") or path.startswith("\\"):
        raise ValueError("relative path must not be absolute")
    normalized = unicodedata.normalize("NFC", path)
    parts: list[str] = []
    for part in normalized.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("relative path must not contain '..'")
        parts.append(part)
    if not parts:
        raise ValueError("relative path must not be empty")
    return "/".join(parts)
