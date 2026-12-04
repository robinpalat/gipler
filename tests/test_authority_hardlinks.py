"""Fail-closed hardlink/SUBTREE conflict tests (B2 policy)."""
from __future__ import annotations

import multiprocessing as mp
import os
from pathlib import Path

import pytest

from gipler_engine.authority import (
    EXCLUSIVE,
    FILE,
    SHARED,
    SUBTREE,
    AuthorityLockManager,
    AuthorityService,
    AuthorityStore,
    ScopeRequest,
    resolve_target,
)
from gipler_engine.contracts.errors import Blocked, Conflict


def _setup(tmp_path: Path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    (root / "dir").mkdir(parents=True)
    outside.mkdir()
    inner = root / "dir" / "file.txt"
    inner.write_text("x", encoding="utf-8")
    link = outside / "link.txt"
    os.link(inner, link)
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="p1")
    return store, service, root, outside, inner, link


def _link(service: AuthorityService, acquisition, execution_id: str):
    service.begin_build(acquisition)
    service.record_created(acquisition, execution_id)
    service.link(acquisition, execution_id)


def test_subtree_then_hardlink_from_outside_is_blocked(tmp_path: Path) -> None:
    store, service, root, outside, inner, link = _setup(tmp_path)
    try:
        tree = service.acquire(
            [ScopeRequest(resolve_target(str(root), SUBTREE), EXCLUSIVE)],
            request_key="tree",
        )
        with pytest.raises(Conflict):
            service.acquire(
                [ScopeRequest(resolve_target(str(link), FILE), EXCLUSIVE)],
                request_key="outside",
            )
        with pytest.raises(Conflict):
            service.acquire(
                [ScopeRequest(resolve_target(str(inner), FILE), EXCLUSIVE)],
                request_key="inside",
            )
        tree.close()
    finally:
        store.close()


def test_hardlink_outside_then_subtree_is_blocked(tmp_path: Path) -> None:
    store, service, root, outside, inner, link = _setup(tmp_path)
    try:
        file_acq = service.acquire(
            [ScopeRequest(resolve_target(str(link), FILE), EXCLUSIVE)],
            request_key="outside",
        )
        with pytest.raises(Conflict):
            service.acquire(
                [ScopeRequest(resolve_target(str(root), SUBTREE), EXCLUSIVE)],
                request_key="tree",
            )
        file_acq.close()
    finally:
        store.close()


def test_single_link_inside_and_unrelated_outside(tmp_path: Path) -> None:
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="p1")
    root = tmp_path / "root"
    (root / "dir").mkdir(parents=True)
    inside = root / "dir" / "plain.txt"
    inside.write_text("x", encoding="utf-8")
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    other = outside_dir / "other.txt"
    other.write_text("y", encoding="utf-8")
    try:
        tree = service.acquire(
            [ScopeRequest(resolve_target(str(root), SUBTREE), EXCLUSIVE)],
            request_key="tree",
        )
        with pytest.raises(Conflict):
            service.acquire(
                [ScopeRequest(resolve_target(str(inside), FILE), EXCLUSIVE)],
                request_key="inside",
            )
        # A single-link file outside the subtree is conclusively independent.
        independent = service.acquire(
            [ScopeRequest(resolve_target(str(other), FILE), EXCLUSIVE)],
            request_key="outside",
        )
        independent.close()
        tree.close()
    finally:
        store.close()


def test_disjoint_subtrees_same_volume_fail_closed(tmp_path: Path) -> None:
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="p1")
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    try:
        a = service.acquire(
            [ScopeRequest(resolve_target(str(first), SUBTREE), EXCLUSIVE)],
            request_key="a",
        )
        with pytest.raises(Conflict):
            service.acquire(
                [ScopeRequest(resolve_target(str(second), SUBTREE), EXCLUSIVE)],
                request_key="b",
            )
        a.close()
        # Shared readers are compatible even on the same volume.
        s1 = service.acquire(
            [ScopeRequest(resolve_target(str(first), SUBTREE), SHARED)],
            request_key="s1",
        )
        s2 = service.acquire(
            [ScopeRequest(resolve_target(str(second), SUBTREE), SHARED)],
            request_key="s2",
        )
        s2.close()
        s1.close()
    finally:
        store.close()


def test_link_added_during_lease_blocks_validation(tmp_path: Path) -> None:
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="p1")
    root = tmp_path / "root"
    root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    target = outside_dir / "plain.txt"
    target.write_text("x", encoding="utf-8")
    try:
        tree = service.acquire(
            [ScopeRequest(resolve_target(str(root), SUBTREE), EXCLUSIVE)],
            request_key="tree",
        )
        file_acq = service.acquire(
            [ScopeRequest(resolve_target(str(target), FILE), EXCLUSIVE)],
            request_key="file",
        )
        _link(service, file_acq, "exec-file")
        file_acq.mark_effect()
        file_acq.validate(file_acq.resource_ids[0], EXCLUSIVE)
        # A non-cooperating link creation makes containment inconclusive.
        os.link(target, root / "injected.txt")
        with pytest.raises(Blocked):
            file_acq.validate(file_acq.resource_ids[0], EXCLUSIVE)
        file_acq.close()
        tree.close()
    finally:
        store.close()


def _worker(store_path, lock_dir, path, kind, mode, instance, results, stop):
    try:
        store = AuthorityStore(store_path)
        locker = AuthorityLockManager(lock_dir)
        service = AuthorityService(store, locker, process_instance_id=instance)
        ident = resolve_target(path, kind)
        acquisition = service.acquire(
            [ScopeRequest(ident, mode)], request_key=f"rk-{instance}"
        )
    except Exception as exc:  # noqa: BLE001
        results.put(f"ERROR:{type(exc).__name__}")
        return
    results.put("OK")
    stop.wait(20)
    acquisition.close()
    store.close()


def test_hardlink_subtree_multiprocess_blocked(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    (root / "dir").mkdir(parents=True)
    outside.mkdir()
    inner = root / "dir" / "file.txt"
    inner.write_text("x", encoding="utf-8")
    link = outside / "link.txt"
    os.link(inner, link)
    store_path = str(tmp_path / "authority.sqlite3")
    lock_dir = str(tmp_path / "locks")
    ctx = mp.get_context("spawn")
    results = ctx.Queue()
    stop = ctx.Event()
    tree = ctx.Process(target=_worker, args=(
        store_path, lock_dir, str(root), SUBTREE, EXCLUSIVE, "tree",
        results, stop,
    ))
    tree.start()
    try:
        assert results.get(timeout=20) == "OK"
        file_proc = ctx.Process(target=_worker, args=(
            store_path, lock_dir, str(link), FILE, EXCLUSIVE, "file",
            results, stop,
        ))
        file_proc.start()
        assert results.get(timeout=20) == "ERROR:Conflict"
        file_proc.join(timeout=20)
    finally:
        stop.set()
        tree.join(timeout=20)


def test_absent_file_outside_subtree_allowed(tmp_path: Path) -> None:
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="p1")
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        tree = service.acquire(
            [ScopeRequest(resolve_target(str(root), SUBTREE), EXCLUSIVE)],
            request_key="tree",
        )
        absent_outside = service.acquire(
            [ScopeRequest(
                resolve_target(str(outside / "new.txt"), FILE), EXCLUSIVE
            )],
            request_key="absent-outside",
        )
        absent_outside.close()
        with pytest.raises(Conflict):
            service.acquire(
                [ScopeRequest(
                    resolve_target(str(root / "new.txt"), FILE), EXCLUSIVE
                )],
                request_key="absent-inside",
            )
        tree.close()
    finally:
        store.close()


def test_file_exclusive_conflicts_with_hardlink_sibling(tmp_path: Path) -> None:
    """Two hardlinked FILE paths are one object; exclusivity is shared."""
    store, service, root, outside, inner, link = _setup(tmp_path)
    try:
        first = service.acquire(
            [ScopeRequest(resolve_target(str(inner), FILE), EXCLUSIVE)],
            request_key="file-first",
        )
        _link(service, first, "file-first-execution")
        try:
            with pytest.raises(Conflict):
                service.acquire(
                    [ScopeRequest(resolve_target(str(link), FILE), EXCLUSIVE)],
                    request_key="file-second",
                )
        finally:
            first.close()
    finally:
        store.close()
