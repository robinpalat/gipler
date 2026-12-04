"""Physical resource identity for durable authority (B2).

Implements the anchor/object identity contract from B2.1:

* ``anchor_key`` identifies a path slot (parent identity + normalized name) and
  exists whether or not the object exists.
* ``object_key`` identifies an existing physical object (volume + object id).
* ``identity_key`` is the current canonical key (object when present, anchor when
  absent).

The module never treats a route as physical identity and fails closed when the
parent identity cannot be established.
"""
from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass

POSIX = "POSIX"
WINDOWS_LOCAL = "WINDOWS_LOCAL"
LOGICAL = "LOGICAL"

CERTAIN = "CERTAIN"
DEGRADED = "DEGRADED"
UNKNOWN = "UNKNOWN"

FILE = "FILE"
SUBTREE = "SUBTREE"
WORKSPACE = "WORKSPACE"


class IdentityError(ValueError):
    """Raised when a stable identity cannot be produced."""


def platform_name() -> str:
    return WINDOWS_LOCAL if os.name == "nt" else POSIX


def normalize_name(name: str, platform: str | None = None) -> str:
    if not name or name in (".", ".."):
        raise IdentityError("resource name must be a normal path component")
    normalized = unicodedata.normalize("NFC", name)
    if (platform or platform_name()) == WINDOWS_LOCAL:
        normalized = normalized.casefold()
    return normalized


@dataclass(frozen=True, slots=True)
class ResourceIdentity:
    kind: str
    platform: str
    anchor_key: str
    object_key: str | None
    identity_key: str
    volume_id: str | None
    object_id: str | None
    parent_object_id: str | None
    normalized_name: str | None
    canonical_path: str
    identity_confidence: str

    @property
    def exists(self) -> bool:
        return self.object_key is not None

    @property
    def is_authorizable(self) -> bool:
        return self.identity_confidence == CERTAIN


def _key(kind: str, *parts: object) -> str:
    return ":".join((kind, *(str(part) for part in parts)))


def anchor_key(
    platform: str, volume_id: str, parent_object_id: str, name: str, kind: str
) -> str:
    return _key(
        "anchor", platform, volume_id, parent_object_id, normalize_name(name, platform), kind
    )


def object_key(platform: str, volume_id: str, object_id: str, kind: str) -> str:
    return _key("object", platform, volume_id, object_id, kind)


def resolve_target(path: str, kind: str = FILE) -> ResourceIdentity:
    """Resolve a filesystem target to its stable identity.

    Symlinks are resolved to the final object. A missing final object is still
    an authorizable *absent target* provided its parent identity is known.
    """
    if kind not in (FILE, SUBTREE):
        raise IdentityError(f"kind {kind!r} is not a filesystem scope")
    if not isinstance(path, str) or not path:
        raise IdentityError("path is required")
    platform = platform_name()
    resolved = os.path.realpath(os.path.abspath(path))
    parent = os.path.dirname(resolved)
    name = os.path.basename(resolved)
    if not name:
        raise IdentityError("target has no final name component")
    try:
        parent_stat = os.stat(parent)
    except OSError as exc:
        raise IdentityError(f"parent identity is unavailable: {exc}") from exc
    volume_id = str(parent_stat.st_dev)
    parent_object_id = str(parent_stat.st_ino)
    normalized = normalize_name(name, platform)
    anchor = anchor_key(platform, volume_id, parent_object_id, normalized, kind)
    object_id: str | None = None
    confidence = CERTAIN
    try:
        target_stat = os.stat(resolved)
    except FileNotFoundError:
        target_stat = None
    except OSError as exc:
        # A target that exists but cannot be inspected is ambiguous.
        return ResourceIdentity(
            kind=kind,
            platform=platform,
            anchor_key=anchor,
            object_key=None,
            identity_key=anchor,
            volume_id=volume_id,
            object_id=None,
            parent_object_id=parent_object_id,
            normalized_name=normalized,
            canonical_path=resolved,
            identity_confidence=UNKNOWN,
        )
    obj_key: str | None = None
    if target_stat is not None:
        if str(target_stat.st_dev) != volume_id:
            # The final object lives on a different volume than its parent
            # (mount/bind); identity remains anchor-based for the slot.
            confidence = DEGRADED
        object_id = str(target_stat.st_ino)
        obj_key = object_key(platform, str(target_stat.st_dev), object_id, kind)
    return ResourceIdentity(
        kind=kind,
        platform=platform,
        anchor_key=anchor,
        object_key=obj_key,
        identity_key=obj_key or anchor,
        volume_id=volume_id,
        object_id=object_id,
        parent_object_id=parent_object_id,
        normalized_name=normalized,
        canonical_path=resolved,
        identity_confidence=confidence,
    )


def resolve_workspace(namespace_id: str, workspace_id: str) -> ResourceIdentity:
    if not namespace_id or not workspace_id:
        raise IdentityError("workspace identity requires namespace and workspace")
    key = _key("anchor", LOGICAL, namespace_id, workspace_id, WORKSPACE)
    return ResourceIdentity(
        kind=WORKSPACE,
        platform=LOGICAL,
        anchor_key=key,
        object_key=None,
        identity_key=key,
        volume_id=None,
        object_id=None,
        parent_object_id=None,
        normalized_name=None,
        canonical_path=f"workspace://{namespace_id}/{workspace_id}",
        identity_confidence=CERTAIN,
    )


def identity_from_paths(paths: list[str], kind: str = FILE) -> tuple[ResourceIdentity, ...]:
    return tuple(resolve_target(path, kind) for path in paths)


def same_physical_object(first: ResourceIdentity, second: ResourceIdentity) -> bool:
    return (
        first.object_key is not None
        and second.object_key is not None
        and first.object_key == second.object_key
    )


def contained_in_subtree(target: ResourceIdentity, subtree_root: ResourceIdentity) -> bool:
    """Return True when ``target`` is the subtree root or a descendant of it.

    Containment walks existing object ids up the parent chain. For absent
    targets, the nearest existing ancestor must be the subtree root or a
    descendant of it; otherwise the identity is unknown and this raises.
    """
    if subtree_root.kind != SUBTREE:
        raise IdentityError("containment requires a SUBTREE root")
    if target.identity_key == subtree_root.identity_key:
        return True
    if target.object_key is not None:
        current = target.canonical_path
        while True:
            parent = os.path.dirname(current)
            if parent == current:
                return False
            try:
                stat = os.stat(parent)
            except OSError as exc:
                raise IdentityError(
                    f"ancestor identity is unavailable: {exc}"
                ) from exc
            if str(stat.st_ino) == subtree_root.object_id and str(
                stat.st_dev
            ) == subtree_root.volume_id:
                return True
            current = parent
    # Absent target: walk the existing ancestor chain of the parent.
    current = os.path.dirname(target.canonical_path)
    while True:
        try:
            stat = os.stat(current)
        except OSError as exc:
            raise IdentityError(
                f"ancestor identity is unavailable: {exc}"
            ) from exc
        if str(stat.st_ino) == subtree_root.object_id and str(
            stat.st_dev
        ) == subtree_root.volume_id:
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent
