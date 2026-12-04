"""Structural validation shared by PSR repository implementations."""
from __future__ import annotations

import re
import unicodedata

from ...contracts.dto import ReferenceSnapshotDTO, SnapshotEntryDTO
from ...contracts.errors import ValidationError

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def validate_snapshot(snapshot: ReferenceSnapshotDTO) -> None:
    identity = snapshot.identity
    metadata = snapshot.metadata
    if not identity.workspace_id or not identity.reference_id:
        raise ValidationError("snapshot workspace and reference ids are required")
    if not identity.snapshot_id:
        raise ValidationError("snapshot id is required")
    if identity.sequence < 1:
        raise ValidationError("snapshot sequence must be positive")
    if snapshot.previous_snapshot_id == identity.snapshot_id:
        raise ValidationError("snapshot cannot supersede itself")
    if not _SHA256_RE.fullmatch(snapshot.manifest_digest.lower()):
        raise ValidationError("snapshot manifest digest must be a SHA-256 value")

    if not metadata.accepted_at or not metadata.capture_id:
        raise ValidationError("snapshot acceptance metadata is incomplete")
    if not metadata.workspace_revision_id:
        raise ValidationError("snapshot workspace revision is required")
    if not metadata.root_identity.root_id or not metadata.root_identity.path:
        raise ValidationError("snapshot root identity is incomplete")
    if not metadata.root_identity.normalization:
        raise ValidationError("snapshot root normalization is required")
    if metadata.root_identity.device < 0 or metadata.root_identity.inode < 0:
        raise ValidationError("snapshot root device/inode must not be negative")

    if str(metadata.capture_status).upper() != "COMPLETE":
        raise ValidationError("only COMPLETE captures can be accepted")
    if str(metadata.capture_availability).upper() != "AVAILABLE":
        raise ValidationError("only AVAILABLE captures can be accepted")
    if not metadata.capture_secure:
        raise ValidationError("insecure captures cannot be accepted")
    if metadata.capture_errors:
        raise ValidationError("captures with errors cannot be accepted")
    if metadata.capture_unstable:
        raise ValidationError("captures with unstable entries cannot be accepted")
    if metadata.capture_cancelled:
        raise ValidationError("cancelled captures cannot be accepted")

    paths: set[str] = set()
    for entry in snapshot.entries:
        validate_entry(entry)
        if entry.relative_path in paths:
            raise ValidationError(
                f"duplicate snapshot path: {entry.relative_path}"
            )
        paths.add(entry.relative_path)


def validate_entry(entry: SnapshotEntryDTO) -> None:
    if not _is_canonical_path(entry.relative_path):
        raise ValidationError(
            f"snapshot path is not canonical relative: {entry.relative_path!r}"
        )
    kind = str(entry.kind).upper()
    if kind not in {"FILE", "DIRECTORY", "SYMLINK"}:
        raise ValidationError(f"snapshot entry kind is invalid: {entry.kind!r}")
    if entry.mode < 0 or entry.mode > 0o7777:
        raise ValidationError(f"snapshot entry mode is invalid: {entry.mode!r}")
    if entry.size < 0:
        raise ValidationError(f"snapshot entry size is negative: {entry.size!r}")

    if kind == "FILE":
        if entry.link_target:
            raise ValidationError("regular files cannot have a link target")
        algorithm = str(entry.hash_algorithm or "sha256").lower()
        if algorithm != "sha256" or not _SHA256_RE.fullmatch(
            entry.content_hash.lower()
        ):
            raise ValidationError(
                "regular files require a valid SHA-256 content hash"
            )
    elif kind == "DIRECTORY":
        if entry.content_hash or entry.link_target:
            raise ValidationError(
                "directories cannot have a content hash or link target"
            )
    else:
        if entry.content_hash:
            raise ValidationError("symlinks cannot have a content hash")
        if not entry.link_target:
            raise ValidationError("symlinks require a textual target")


def _is_canonical_path(value: str) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if value.startswith(("/", "\\")):
        return False
    if unicodedata.normalize("NFC", value) != value:
        return False
    parts = value.split("/")
    return all(part not in ("", ".", "..") for part in parts)
