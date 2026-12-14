"""Multi-process concurrency tests for durable authority (B2)."""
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
from gipler_engine.contracts.errors import Conflict


def _worker(store_path: str, lock_dir: str, path: str, kind: str, mode: str,
            instance: str, results, stop, crash: bool = False) -> None:
    try:
        store = AuthorityStore(store_path)
        locker = AuthorityLockManager(lock_dir)
        svc = AuthorityService(store, locker, process_instance_id=instance)
        ident = resolve_target(path, kind)
        acquisition = svc.acquire([ScopeRequest(ident, mode)],
                                  request_key=f"rk-{instance}")
        svc.begin_build(acquisition)
        svc.record_created(acquisition, f"exec-{instance}")
        svc.link(acquisition, f"exec-{instance}")
    except Exception as exc:  # noqa: BLE001 - reported to parent
        results.put(f"ERROR:{type(exc).__name__}")
        return
    results.put("OK")
    if crash:
        results.close()
        results.join_thread()
        os._exit(0)
    stop.wait(20)
    acquisition.close()
    store.close()


def _ctx():
    return mp.get_context("spawn")


def _make_file(root: Path, name: str = "a.txt") -> Path:
    (root / "dir").mkdir(parents=True, exist_ok=True)
    path = root / "dir" / name
    path.write_text("x", encoding="utf-8")
    return path


def _setup(tmp_path: Path):
    return (
        str(tmp_path / "authority.sqlite3"),
        str(tmp_path / "locks"),
    )


def test_two_processes_exclusive_same_resource(tmp_path: Path) -> None:
    store_path, lock_dir = _setup(tmp_path)
    target = _make_file(tmp_path)
    ctx = _ctx()
    results = ctx.Queue()
    stop = ctx.Event()
    procs = [
        ctx.Process(target=_worker, args=(
            store_path, lock_dir, str(target), FILE, EXCLUSIVE,
            f"p{i}", results, stop,
        ))
        for i in range(2)
    ]
    for proc in procs:
        proc.start()
    try:
        outcomes = sorted(results.get(timeout=20) for _ in procs)
        assert outcomes == ["ERROR:Conflict", "OK"]
    finally:
        stop.set()
        for proc in procs:
            proc.join(timeout=20)


def test_two_processes_shared_same_resource(tmp_path: Path) -> None:
    store_path, lock_dir = _setup(tmp_path)
    target = _make_file(tmp_path)
    ctx = _ctx()
    results = ctx.Queue()
    stop = ctx.Event()
    procs = [
        ctx.Process(target=_worker, args=(
            store_path, lock_dir, str(target), FILE, SHARED,
            f"s{i}", results, stop,
        ))
        for i in range(2)
    ]
    for proc in procs:
        proc.start()
    try:
        outcomes = sorted(results.get(timeout=20) for _ in procs)
        assert outcomes == ["OK", "OK"]
    finally:
        stop.set()
        for proc in procs:
            proc.join(timeout=20)


def test_shared_blocks_exclusive(tmp_path: Path) -> None:
    store_path, lock_dir = _setup(tmp_path)
    target = _make_file(tmp_path)
    ctx = _ctx()
    results = ctx.Queue()
    stop = ctx.Event()
    shared = ctx.Process(target=_worker, args=(
        store_path, lock_dir, str(target), FILE, SHARED, "shared", results, stop,
    ))
    shared.start()
    try:
        assert results.get(timeout=20) == "OK"
        exclusive = ctx.Process(target=_worker, args=(
            store_path, lock_dir, str(target), FILE, EXCLUSIVE,
            "exclusive", results, stop,
        ))
        exclusive.start()
        assert results.get(timeout=20) == "ERROR:Conflict"
        exclusive.join(timeout=20)
    finally:
        stop.set()
        shared.join(timeout=20)


def test_subtree_blocks_descendant_file(tmp_path: Path) -> None:
    store_path, lock_dir = _setup(tmp_path)
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    file_path = root / "sub" / "a.txt"
    file_path.write_text("x", encoding="utf-8")
    ctx = _ctx()
    results = ctx.Queue()
    stop = ctx.Event()
    tree = ctx.Process(target=_worker, args=(
        store_path, lock_dir, str(root), SUBTREE, EXCLUSIVE, "tree", results, stop,
    ))
    tree.start()
    try:
        assert results.get(timeout=20) == "OK"
        file_proc = ctx.Process(target=_worker, args=(
            store_path, lock_dir, str(file_path), FILE, EXCLUSIVE,
            "desc", results, stop,
        ))
        file_proc.start()
        assert results.get(timeout=20) == "ERROR:Conflict"
        file_proc.join(timeout=20)
    finally:
        stop.set()
        tree.join(timeout=20)


def test_absent_target_anchor_exclusion(tmp_path: Path) -> None:
    store_path, lock_dir = _setup(tmp_path)
    (tmp_path / "dir").mkdir()
    absent = str(tmp_path / "dir" / "new.txt")
    ctx = _ctx()
    results = ctx.Queue()
    stop = ctx.Event()
    procs = [
        ctx.Process(target=_worker, args=(
            store_path, lock_dir, absent, FILE, EXCLUSIVE, f"a{i}", results, stop,
        ))
        for i in range(2)
    ]
    for proc in procs:
        proc.start()
    try:
        outcomes = sorted(results.get(timeout=20) for _ in procs)
        assert outcomes == ["ERROR:Conflict", "OK"]
    finally:
        stop.set()
        for proc in procs:
            proc.join(timeout=20)


def test_crashed_owner_keeps_durable_authority(tmp_path: Path) -> None:
    store_path, lock_dir = _setup(tmp_path)
    target = _make_file(tmp_path)
    ctx = _ctx()
    results = ctx.Queue()
    stop = ctx.Event()
    crashing = ctx.Process(target=_worker, args=(
        store_path, lock_dir, str(target), FILE, EXCLUSIVE,
        "crash", results, stop, True,
    ))
    crashing.start()
    assert results.get(timeout=20) == "OK"
    crashing.join(timeout=20)
    # OS lock is gone, but the durable lease remains: a new owner is blocked.
    store = AuthorityStore(store_path)
    locker = AuthorityLockManager(lock_dir)
    svc = AuthorityService(store, locker, process_instance_id="new-owner")
    ident = resolve_target(str(target), FILE)
    with pytest.raises(Conflict):
        svc.acquire([ScopeRequest(ident, EXCLUSIVE)], request_key="rk-new")
    store.close()
