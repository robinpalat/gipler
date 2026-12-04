"""Safe parent-directory creation and cleanup tests."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from gipler_engine.infrastructure.publishing.directory_creator import (
    DirectoryCreationError,
    SafeDirectoryCreator,
)
from gipler_engine.infrastructure.runtime.cancellation import CooperativeCancellationToken


def _prepare(root: Path, relative: str, *, creator=None, cancellation=None):
    return (creator or SafeDirectoryCreator()).prepare(
        str(root), relative, cancellation=cancellation
    )


def test_creates_missing_parents_with_umask_mode(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    old_mask = os.umask(0o022)
    try:
        preparation = _prepare(root, "a/b/new.txt")
    finally:
        os.umask(old_mask)
    assert [item.relative_path for item in preparation.created] == ["a", "a/b"]
    assert preparation.parent_path == str(root / "a" / "b")
    assert preparation.parent_identity["device"] == (root / "a" / "b").stat().st_dev
    assert (root / "a" / "b").is_dir()
    assert stat.S_IMODE((root / "a" / "b").stat().st_mode) == 0o755
    assert not (root / "a" / "b" / "new.txt").exists()


def test_existing_parents_are_reused_not_claimed(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    (root / "a" / "b").mkdir(parents=True)
    preparation = _prepare(root, "a/b/new.txt")
    assert preparation.created == ()
    assert str(root / "a") in preparation.preexisting
    assert str(root / "a" / "b") in preparation.preexisting


def test_symlink_intermediate_blocks_without_touching_target(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "a").symlink_to(outside, target_is_directory=True)
    with pytest.raises(DirectoryCreationError):
        _prepare(root, "a/b/new.txt")
    assert not (outside / "b").exists()


def test_regular_file_intermediate_blocks(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    (root / "a").write_text("not a directory", encoding="utf-8")
    with pytest.raises(DirectoryCreationError):
        _prepare(root, "a/new.txt")
    assert (root / "a").is_file()


def test_symlink_root_is_rejected(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    root = tmp_path / "reference"
    root.symlink_to(real, target_is_directory=True)
    with pytest.raises(DirectoryCreationError):
        _prepare(root, "new.txt")
    assert not (real / "new.txt").exists()


@pytest.mark.parametrize("relative", ("", "/absolute", "../outside", "a/../b"))
def test_invalid_relative_paths_are_rejected(tmp_path: Path, relative: str) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    with pytest.raises(DirectoryCreationError):
        _prepare(root, relative)


def test_cleanup_removes_only_created_empty_directories_in_reverse(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    creator = SafeDirectoryCreator()
    preparation = _prepare(root, "a/b/new.txt", creator=creator)
    report = creator.cleanup(preparation, in_use=lambda path: False)
    assert report.complete
    assert [Path(item).name for item in report.removed] == ["b", "a"]
    assert not (root / "a").exists()


def test_cleanup_preserves_nonempty_directories_and_reports_them(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    creator = SafeDirectoryCreator()
    preparation = _prepare(root, "a/b/new.txt", creator=creator)
    (root / "a" / "b" / "keep.txt").write_text("keep", encoding="utf-8")
    report = creator.cleanup(preparation, in_use=lambda path: False)
    assert not report.safe
    assert str(root / "a" / "b") in report.remaining
    assert (root / "a" / "b" / "keep.txt").is_file()


def test_cleanup_never_removes_preexisting_directories(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    (root / "a").mkdir(parents=True)
    creator = SafeDirectoryCreator()
    preparation = _prepare(root, "a/b/new.txt", creator=creator)
    report = creator.cleanup(preparation, in_use=lambda path: False)
    assert report.removed == (str(root / "a" / "b"),)
    assert (root / "a").is_dir()


def test_cleanup_skips_identity_mismatch_and_symlink(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    creator = SafeDirectoryCreator()
    preparation = _prepare(root, "a/b/new.txt", creator=creator)
    (root / "a" / "b").rmdir()
    (root / "a" / "b").symlink_to(outside, target_is_directory=True)
    report = creator.cleanup(preparation, in_use=lambda path: False)
    assert not report.safe
    assert (outside).is_dir()
    assert (root / "a" / "b").is_symlink()


def test_cleanup_skips_directories_in_use_by_another_operation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    creator = SafeDirectoryCreator()
    preparation = _prepare(root, "a/b/new.txt", creator=creator)
    report = creator.cleanup(
        preparation,
        in_use=lambda path: path == str(root / "a" / "b"),
    )
    assert not report.safe
    assert str(root / "a" / "b") in report.remaining
    assert (root / "a" / "b").is_dir()


def test_cleanup_without_concurrency_check_does_not_remove(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    creator = SafeDirectoryCreator()
    preparation = _prepare(root, "a/new.txt", creator=creator)
    report = creator.cleanup(preparation)
    assert not report.safe
    assert (root / "a").is_dir()


def test_cancellation_before_prepare_does_not_create(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    token = CooperativeCancellationToken()
    token.cancel()
    with pytest.raises(DirectoryCreationError) as raised:
        _prepare(root, "a/new.txt", cancellation=token)
    assert raised.value.cancelled
    assert not (root / "a").exists()


def test_cancellation_during_cleanup_preserves_directories(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    creator = SafeDirectoryCreator()
    preparation = _prepare(root, "a/b/new.txt", creator=creator)
    token = CooperativeCancellationToken()
    token.cancel()
    report = creator.cleanup(
        preparation, in_use=lambda path: False, cancellation=token
    )
    assert not report.safe
    assert (root / "a" / "b").is_dir()


def test_preparation_evidence_is_structured(tmp_path: Path) -> None:
    root = tmp_path / "reference"
    root.mkdir()
    preparation = _prepare(root, "a/new.txt")
    evidence = preparation.evidence()
    assert evidence["root"] == str(root)
    assert evidence["relative_path"] == "a/new.txt"
    assert evidence["created"][0]["relative_path"] == "a"
    assert evidence["parent_identity"]["inode"] == (
        root / "a"
    ).stat().st_ino
