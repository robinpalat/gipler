"""Read-only snapshot-based Master absence proposal."""
from __future__ import annotations

from types import SimpleNamespace

from gipler_engine.application.psr.absence import absent_master_files


def _snapshot_entry(path: str, kind: str, content_hash: str = "a" * 64):
    return SimpleNamespace(
        relative_path=path,
        kind=kind,
        content_hash=content_hash,
        link_target="",
    )


def _master_entry(
    path: str,
    kind: str = "FILE",
    present: bool = True,
    comparison: str = "ONLY_MASTER",
    present_in_reference: bool = False,
):
    return SimpleNamespace(
        relative_path=path,
        kind=kind,
        left_kind=kind,
        present_in_master=present,
        present_in_reference=present_in_reference,
        comparison=comparison,
    )


def _snapshot(*entries):
    return SimpleNamespace(entries=tuple(entries), entry_count=len(entries))


def test_master_file_absent_from_snapshot_is_candidate() -> None:
    assert absent_master_files(
        _snapshot(_snapshot_entry("present.txt", "FILE")),
        (_master_entry("present.txt"), _master_entry("absent.txt")),
    ) == ("absent.txt",)


def test_content_hash_difference_does_not_make_candidate() -> None:
    snapshot = _snapshot(_snapshot_entry("same.txt", "FILE", "a" * 64))
    master = (_master_entry("same.txt"),)
    assert absent_master_files(snapshot, master) == ()


def test_master_directory_absent_from_snapshot_is_not_candidate() -> None:
    snapshot = _snapshot()
    master = (_master_entry("empty-dir", "DIRECTORY"),)
    assert absent_master_files(snapshot, master) == ()


def test_reference_only_and_non_master_entries_are_ignored() -> None:
    snapshot = _snapshot()
    master = (
        _master_entry("master-only.txt"),
        _master_entry(
            "now-in-reference.txt",
            comparison="CONTENT_DIFFERENT",
            present_in_reference=True,
        ),
    )
    assert absent_master_files(snapshot, master) == ("master-only.txt",)


def test_idiomin_core_paths_are_candidates_when_only_in_master() -> None:
    paths = (
        "ifs/grmr.sh",
        "ifs/notes.sh",
        "ifs/rename_txn.sh",
        "gui/yad_list_touch.sh",
    )
    snapshot = _snapshot(_snapshot_entry("ifs/present.sh", "FILE"))
    master = tuple(_master_entry(path) for path in paths)
    assert absent_master_files(snapshot, master) == tuple(sorted(paths))


def test_current_reference_membership_wins_over_older_snapshot_absence() -> None:
    snapshot = _snapshot()
    master = (
        _master_entry(
            "ifs/grmr.sh",
            comparison="CONTENT_DIFFERENT",
            present_in_reference=True,
        ),
    )
    assert absent_master_files(snapshot, master) == ()


def test_paths_are_normalized_and_sorted() -> None:
    snapshot = _snapshot()
    master = (
        _master_entry("z.txt"),
        _master_entry("./a//file.txt"),
        _master_entry("a/file.txt"),
    )
    assert absent_master_files(snapshot, master) == ("a/file.txt", "z.txt")
