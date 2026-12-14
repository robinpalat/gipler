"""Identity tests for the durable authority subsystem (B2)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from gipler_engine.authority import (
    CERTAIN,
    FILE,
    SUBTREE,
    WORKSPACE,
    IdentityError,
    contained_in_subtree,
    normalize_name,
    resolve_target,
    resolve_workspace,
)


def _write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_existing_object_has_object_and_anchor(tmp_path: Path) -> None:
    target = _write(tmp_path / "dir" / "a.txt")
    ident = resolve_target(str(target), FILE)
    assert ident.exists
    assert ident.object_key is not None
    assert ident.identity_key == ident.object_key
    assert ident.anchor_key.startswith("anchor:")
    assert ident.object_key.startswith("object:")
    assert ident.identity_confidence == CERTAIN


def test_absent_target_has_anchor_only(tmp_path: Path) -> None:
    (tmp_path / "dir").mkdir()
    ident = resolve_target(str(tmp_path / "dir" / "missing.txt"), FILE)
    assert not ident.exists
    assert ident.object_key is None
    assert ident.identity_key == ident.anchor_key
    assert ident.parent_object_id is not None


def test_hardlinks_share_object_but_not_anchor(tmp_path: Path) -> None:
    first = _write(tmp_path / "a.txt")
    second = tmp_path / "b.txt"
    os.link(first, second)
    ida = resolve_target(str(first), FILE)
    idb = resolve_target(str(second), FILE)
    assert ida.object_key == idb.object_key
    assert ida.anchor_key != idb.anchor_key


def test_symlink_resolves_to_object(tmp_path: Path) -> None:
    real = _write(tmp_path / "real.txt")
    link = tmp_path / "link.txt"
    os.symlink(real, link)
    id_link = resolve_target(str(link), FILE)
    id_real = resolve_target(str(real), FILE)
    assert id_link.object_key == id_real.object_key


def test_missing_parent_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(IdentityError):
        resolve_target(str(tmp_path / "nope" / "x.txt"), FILE)


def test_subtree_containment_existing_and_absent(tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    file_inside = _write(root / "sub" / "a.txt")
    root_id = resolve_target(str(root), SUBTREE)
    inside_id = resolve_target(str(file_inside), FILE)
    absent_id = resolve_target(str(root / "sub" / "new.txt"), FILE)
    outside_id = resolve_target(str(_write(tmp_path / "other.txt")), FILE)
    assert contained_in_subtree(inside_id, root_id)
    assert contained_in_subtree(absent_id, root_id)
    assert not contained_in_subtree(outside_id, root_id)


def test_workspace_is_logical() -> None:
    ident = resolve_workspace("ns", "ws-1")
    assert ident.kind == WORKSPACE
    assert ident.platform == "LOGICAL"
    assert ident.object_key is None
    assert ident.identity_confidence == CERTAIN


def test_windows_name_normalization_is_casefold() -> None:
    assert normalize_name("File.TXT", "WINDOWS_LOCAL") == "file.txt"
    assert normalize_name("File.TXT", "POSIX") == "File.TXT"
