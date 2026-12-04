"""Descriptor-relative deletion of one regular file with identity checks."""
from __future__ import annotations

import hashlib
import os
import stat

from ...contracts.dto import DeletionResultDTO


class LocalSafeFileDeleter:
    """Delete one regular file without following symlinks or recursing."""

    def delete(
        self,
        *,
        destination_root: str,
        relative_path: str,
        expected_device: int,
        expected_inode: int,
        expected_size: int,
        expected_hash: str,
        source_root: str,
        source_relative_path: str,
        cancellation: object | None = None,
    ) -> DeletionResultDTO:
        expected_hash = str(expected_hash or "").lower()
        if not self._is_sha256(expected_hash):
            return DeletionResultDTO(
                "BLOCKED", detail="delete requires a valid expected hash"
            )
        if int(expected_device) <= 0 or int(expected_inode) <= 0:
            return DeletionResultDTO(
                "BLOCKED", detail="delete requires destination identity"
            )
        parts = tuple(
            part for part in str(relative_path or "").split("/")
            if part not in ("", ".")
        )
        if (
            not parts
            or any(part == ".." or "\x00" in part for part in parts)
            or str(relative_path).startswith("/")
        ):
            return DeletionResultDTO("BLOCKED", detail="delete path is invalid")
        if self._cancelled(cancellation):
            return DeletionResultDTO("CANCELLED", detail="cancelled before delete")
        if self._exists(source_root, source_relative_path):
            return DeletionResultDTO(
                "BLOCKED", detail="source path exists; delete is not allowed"
            )

        parent_fd = -1
        target_fd = -1
        try:
            parent_fd = self._open_parent(destination_root, parts[:-1])
            name = parts[-1]
            try:
                target_fd = os.open(
                    name,
                    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                    dir_fd=parent_fd,
                )
            except FileNotFoundError:
                return DeletionResultDTO(
                    "BLOCKED", detail="destination disappeared before delete"
                )
            except OSError as exc:
                return DeletionResultDTO(
                    "BLOCKED", detail=f"destination cannot be opened safely: {exc}"
                )
            before = os.fstat(target_fd)
            if not stat.S_ISREG(before.st_mode):
                return DeletionResultDTO(
                    "BLOCKED", detail="destination is not a regular file"
                )
            if before.st_nlink != 1:
                return DeletionResultDTO(
                    "BLOCKED", detail="destination has multiple hard links"
                )
            if (
                int(before.st_dev), int(before.st_ino)
            ) != (int(expected_device), int(expected_inode)):
                return DeletionResultDTO(
                    "BLOCKED", detail="destination identity changed"
                )
            if int(before.st_size) != int(expected_size):
                return DeletionResultDTO(
                    "BLOCKED", detail="destination size changed"
                )
            digest = self._hash_fd(target_fd)
            after_hash = os.fstat(target_fd)
            if (
                int(after_hash.st_dev), int(after_hash.st_ino),
                int(after_hash.st_size),
            ) != (
                int(before.st_dev), int(before.st_ino), int(before.st_size)
            ):
                return DeletionResultDTO(
                    "BLOCKED", detail="destination changed while hashing"
                )
            if digest != expected_hash:
                return DeletionResultDTO(
                    "BLOCKED", detail="destination hash changed"
                )
            if self._cancelled(cancellation):
                return DeletionResultDTO(
                    "CANCELLED", detail="cancelled before delete"
                )
            if self._exists(source_root, source_relative_path):
                return DeletionResultDTO(
                    "BLOCKED",
                    detail="source appeared before delete; delete is not allowed",
                )
            try:
                current = os.stat(
                    name, dir_fd=parent_fd, follow_symlinks=False
                )
            except FileNotFoundError:
                return DeletionResultDTO(
                    "BLOCKED", detail="destination disappeared before delete"
                )
            except OSError as exc:
                return DeletionResultDTO(
                    "BLOCKED", detail=f"destination could not be rechecked: {exc}"
                )
            if (
                not stat.S_ISREG(current.st_mode)
                or (int(current.st_dev), int(current.st_ino))
                != (int(before.st_dev), int(before.st_ino))
            ):
                return DeletionResultDTO(
                    "BLOCKED", detail="destination was substituted before delete"
                )
            try:
                os.unlink(name, dir_fd=parent_fd)
            except OSError as exc:
                return DeletionResultDTO(
                    "FAILED", detail=f"destination could not be deleted: {exc}"
                )
            try:
                os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError as exc:
                return DeletionResultDTO(
                    "RECONCILIATION_REQUIRED",
                    deleted=True,
                    durability="unconfirmed",
                    device=int(before.st_dev),
                    inode=int(before.st_ino),
                    size=int(before.st_size),
                    sha256=digest,
                    detail=f"deletion could not be verified: {exc}",
                )
            else:
                return DeletionResultDTO(
                    "RECONCILIATION_REQUIRED",
                    deleted=True,
                    durability="unconfirmed",
                    device=int(before.st_dev),
                    inode=int(before.st_ino),
                    size=int(before.st_size),
                    sha256=digest,
                    detail="destination remains after delete",
                )
            durability = "confirmed"
            try:
                os.fsync(parent_fd)
            except OSError:
                durability = "unconfirmed"
            return DeletionResultDTO(
                "DELETED",
                deleted=True,
                durability=durability,
                device=int(before.st_dev),
                inode=int(before.st_ino),
                size=int(before.st_size),
                sha256=digest,
                detail="deleted and verified absent",
            )
        except OSError as exc:
            return DeletionResultDTO(
                "BLOCKED", detail=f"destination parent is unsafe: {exc}"
            )
        finally:
            if target_fd >= 0:
                try:
                    os.close(target_fd)
                except OSError:
                    pass
            if parent_fd >= 0:
                try:
                    os.close(parent_fd)
                except OSError:
                    pass

    @staticmethod
    def _open_parent(root: str, parts: tuple[str, ...]) -> int:
        flags = (
            os.O_RDONLY
            | getattr(os, "O_DIRECTORY", 0)
            | getattr(os, "O_NOFOLLOW", 0)
        )
        current = os.open(root, flags)
        try:
            for part in parts:
                child = os.open(part, flags, dir_fd=current)
                os.close(current)
                current = child
            return current
        except BaseException:
            os.close(current)
            raise

    @staticmethod
    def _exists(root: str, relative_path: str) -> bool:
        try:
            os.lstat(os.path.join(root, *relative_path.split("/")))
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return True

    @staticmethod
    def _hash_fd(descriptor: int) -> str:
        os.lseek(descriptor, 0, os.SEEK_SET)
        digest = hashlib.sha256()
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _is_sha256(value: str) -> bool:
        return (
            len(value) == 64
            and all(character in "0123456789abcdef" for character in value)
        )

    @staticmethod
    def _cancelled(cancellation: object | None) -> bool:
        return cancellation is not None and bool(
            getattr(cancellation, "cancelled", False)
        )
