"""Descriptor-relative deletion safety checks."""
from __future__ import annotations

import hashlib
import os
from types import SimpleNamespace
from pathlib import Path

from gipler_engine.infrastructure.publishing.file_deleter import (
    LocalSafeFileDeleter,
)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _delete(root: Path, target: Path, source: Path, **overrides):
    stat = target.lstat()
    values = {
        "destination_root": str(root),
        "relative_path": target.relative_to(root).as_posix(),
        "expected_device": int(stat.st_dev),
        "expected_inode": int(stat.st_ino),
        "expected_size": int(stat.st_size),
        "expected_hash": _digest(target),
        "source_root": str(source),
        "source_relative_path": target.relative_to(root).as_posix(),
        "cancellation": None,
    }
    values.update(overrides)
    return LocalSafeFileDeleter().delete(**values)


def test_delete_zero_length_file_is_verified(tmp_path: Path) -> None:
    destination = tmp_path / "ref"
    source = tmp_path / "master"
    destination.mkdir()
    source.mkdir()
    target = destination / "empty.txt"
    target.write_bytes(b"")
    result = _delete(destination, target, source)
    assert result.status == "DELETED"
    assert result.deleted is True
    assert result.durability == "confirmed"
    assert result.size == 0
    assert not target.exists()
    assert destination.is_dir()


def test_source_appearance_blocks_delete(tmp_path: Path) -> None:
    destination = tmp_path / "ref"
    source = tmp_path / "master"
    destination.mkdir()
    source.mkdir()
    target = destination / "file.txt"
    target.write_text("content", encoding="utf-8")
    (source / "file.txt").write_text("appeared", encoding="utf-8")
    result = _delete(destination, target, source)
    assert result.status == "BLOCKED"
    assert result.deleted is False
    assert target.read_text() == "content"


def test_symlink_destination_is_not_followed_or_deleted(tmp_path: Path) -> None:
    destination = tmp_path / "ref"
    source = tmp_path / "master"
    destination.mkdir()
    source.mkdir()
    target = destination / "file.txt"
    target.write_text("content", encoding="utf-8")
    link = destination / "link.txt"
    link.symlink_to(target)
    result = _delete(destination, link, source)
    assert result.status == "BLOCKED"
    assert link.is_symlink()
    assert target.read_text() == "content"


def test_hardlinked_destination_is_blocked(tmp_path: Path) -> None:
    destination = tmp_path / "ref"
    source = tmp_path / "master"
    destination.mkdir()
    source.mkdir()
    target = destination / "file.txt"
    target.write_text("content", encoding="utf-8")
    os.link(target, destination / "alias.txt")
    result = _delete(destination, target, source)
    assert result.status == "BLOCKED"
    assert target.read_text() == "content"
    assert (destination / "alias.txt").read_text() == "content"


def test_identity_hash_and_size_changes_are_blocked(tmp_path: Path) -> None:
    destination = tmp_path / "ref"
    source = tmp_path / "master"
    destination.mkdir()
    source.mkdir()
    target = destination / "file.txt"
    target.write_text("content", encoding="utf-8")
    stat = target.lstat()

    assert _delete(
        destination, target, source,
        expected_inode=int(stat.st_ino) + 1,
    ).status == "BLOCKED"
    assert _delete(
        destination, target, source,
        expected_hash="0" * 64,
    ).status == "BLOCKED"
    assert _delete(
        destination, target, source,
        expected_size=int(stat.st_size) + 1,
    ).status == "BLOCKED"
    assert target.read_text() == "content"


def test_cancelled_delete_has_no_effect(tmp_path: Path) -> None:
    destination = tmp_path / "ref"
    source = tmp_path / "master"
    destination.mkdir()
    source.mkdir()
    target = destination / "file.txt"
    target.write_text("content", encoding="utf-8")
    result = _delete(
        destination,
        target,
        source,
        cancellation=SimpleNamespace(cancelled=True),
    )
    assert result.status == "CANCELLED"
    assert target.read_text() == "content"
