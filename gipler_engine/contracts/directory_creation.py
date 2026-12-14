"""Contracts for safe destination parent-directory creation."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class DirectoryRecord:
    relative_path: str
    absolute_path: str
    device: int
    inode: int
    mode: int
    order: int

    def identity(self) -> dict:
        return {
            "device": int(self.device),
            "inode": int(self.inode),
            "mode": int(self.mode),
        }


@dataclass(frozen=True, slots=True)
class DirectoryPreparation:
    root: str
    relative_path: str
    parent_path: str
    parent_identity: dict
    created: tuple[DirectoryRecord, ...] = ()
    preexisting: tuple[str, ...] = ()

    def evidence(self) -> dict:
        return {
            "root": self.root,
            "relative_path": self.relative_path,
            "parent_path": self.parent_path,
            "parent_identity": dict(self.parent_identity),
            "created": [
                {
                    "relative_path": item.relative_path,
                    "absolute_path": item.absolute_path,
                    "order": item.order,
                    **item.identity(),
                }
                for item in self.created
            ],
            "preexisting": list(self.preexisting),
        }


@dataclass(frozen=True, slots=True)
class DirectoryCleanupReport:
    safe: bool
    removed: tuple[str, ...] = ()
    remaining: tuple[str, ...] = ()
    message: str = ""

    @property
    def complete(self) -> bool:
        return self.safe and not self.remaining

    def evidence(self) -> dict:
        return {
            "safe": bool(self.safe),
            "removed": list(self.removed),
            "remaining": list(self.remaining),
            "message": self.message,
        }


class DirectoryCreationError(Exception):
    def __init__(
        self,
        preparation: DirectoryPreparation,
        message: str,
        *,
        cancelled: bool = False,
        code: str = "",
    ) -> None:
        super().__init__(message)
        self.preparation = preparation
        self.cancelled = cancelled
        self.code = code


class DirectoryCreator(Protocol):
    def prepare(
        self,
        root: str,
        relative_path: str,
        *,
        cancellation: object | None = None,
        expected_identities: dict[str, tuple[int, int]] | None = None,
    ) -> DirectoryPreparation: ...

    def prepare_directory(
        self,
        root: str,
        relative_path: str,
        *,
        cancellation: object | None = None,
        expected_identities: dict[str, tuple[int, int]] | None = None,
    ) -> DirectoryPreparation: ...

    def cleanup(
        self,
        preparation: DirectoryPreparation,
        *,
        in_use=None,
        cancellation: object | None = None,
    ) -> DirectoryCleanupReport: ...
