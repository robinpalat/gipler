"""In-memory hierarchical destination reservations with ownership."""
from __future__ import annotations

import os
import threading
import uuid
from dataclasses import dataclass, field

from ...contracts.tree_durable import normalize_destination_path


@dataclass(frozen=True, slots=True)
class ReservationOwner:
    """Opaque ownership token issued by a TargetReservationRegistry."""

    owner_id: str
    _token: object = field(default_factory=object, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class _Entry:
    owner: ReservationOwner | None


class TargetReservationRegistry:
    """Reserve absolute destination paths and their descendant subtrees.

    Paths are normalized lexically with abspath/normpath/normcase. Symlinks are
    deliberately not resolved: physical equivalence through symlinks is not an
    authorization mechanism in Gipler. Reservation conflicts are component-aware,
    so ``tree/a`` and ``tree/abc`` do not conflict.
    """

    def __init__(
        self, legacy_paths: set[str] | None = None,
        lock: threading.RLock | None = None,
    ) -> None:
        self._lock = lock or threading.RLock()
        self._entries: dict[str, _Entry] = {}
        self._valid_tokens: set[int] = set()
        self._legacy_paths = legacy_paths

    # -- ownership -----------------------------------------------------
    def new_owner(self) -> ReservationOwner:
        owner = ReservationOwner(f"owner-{uuid.uuid4().hex}")
        with self._lock:
            self._valid_tokens.add(id(owner._token))
        return owner

    def is_valid_owner(self, owner: object | None) -> bool:
        if not isinstance(owner, ReservationOwner):
            return False
        with self._lock:
            return id(owner._token) in self._valid_tokens

    # -- path normalization -------------------------------------------
    @staticmethod
    def normalize(path: str) -> str:
        return normalize_destination_path(path)

    @staticmethod
    def _overlaps(first: str, second: str) -> bool:
        if first == second:
            return True
        try:
            common = os.path.commonpath((first, second))
        except ValueError:
            return False
        return common == first or common == second

    def _active_paths_locked(self) -> set[str]:
        paths = set(self._entries)
        if self._legacy_paths is not None:
            paths.update(self._legacy_paths)
        return paths

    def _owner_for_locked(self, path: str) -> ReservationOwner | None:
        entry = self._entries.get(path)
        return entry.owner if entry is not None else None

    # -- claim/release -------------------------------------------------
    def reserve_subtree(
        self, path: str, owner: ReservationOwner | None,
    ) -> bool:
        if owner is None:
            return False
        return self.claim(path, owner)

    def claim(
        self,
        path: str,
        owner: ReservationOwner | None = None,
        *,
        allow_same_owner_descendant: bool = True,
    ) -> bool:
        normalized = self.normalize(path)
        if owner is not None and not self.is_valid_owner(owner):
            return False
        with self._lock:
            for active in self._active_paths_locked():
                if not self._overlaps(normalized, active):
                    continue
                active_owner = self._owner_for_locked(active)
                if (
                    active_owner is not None
                    and owner is not None
                    and active_owner is owner
                    and normalized != active
                    and allow_same_owner_descendant
                ):
                    continue
                return False
            entry = _Entry(owner)
            self._entries[normalized] = entry
            if self._legacy_paths is not None:
                self._legacy_paths.add(normalized)
            return True

    def release(self, path: str, owner: ReservationOwner | None = None) -> bool:
        normalized = self.normalize(path)
        if owner is not None and not self.is_valid_owner(owner):
            return False
        with self._lock:
            entry = self._entries.get(normalized)
            if entry is None:
                if owner is not None:
                    return False
                if self._legacy_paths is not None and normalized in self._legacy_paths:
                    self._legacy_paths.discard(normalized)
                    return True
                return False
            if entry.owner is not owner:
                return False
            removed = [
                active for active, item in self._entries.items()
                if item.owner is owner and (
                    active == normalized
                    or active.startswith(normalized + os.sep)
                )
            ]
            for active in removed:
                del self._entries[active]
                if self._legacy_paths is not None:
                    self._legacy_paths.discard(active)
            return True

    def owner_covers(
        self, path: str, owner: ReservationOwner | None,
    ) -> bool:
        normalized = self.normalize(path)
        if owner is None or not self.is_valid_owner(owner):
            return False
        with self._lock:
            for active, entry in self._entries.items():
                if entry.owner is not owner:
                    continue
                if normalized == active or normalized.startswith(active + os.sep):
                    return True
            return False

    def active_paths(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._active_paths_locked()))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            if self._legacy_paths is not None:
                self._legacy_paths.clear()
