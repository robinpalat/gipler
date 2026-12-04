"""Canonical OS lock manager tests (B2)."""
from __future__ import annotations

import multiprocessing as mp
import os
import time
from pathlib import Path

import pytest

from gipler_engine.authority import (
    EXCLUSIVE,
    SHARED,
    AuthorityLockManager,
    LockSpec,
)
from gipler_engine.contracts.errors import Conflict


def _worker_hold(lock_dir: str, key: str, mode: str, ready, stop) -> None:
    manager = AuthorityLockManager(lock_dir)
    try:
        held = manager.acquire([LockSpec(key, mode, 0)])
    except Exception as exc:  # pragma: no cover - reported via queue
        ready.put(f"ERROR:{type(exc).__name__}")
        return
    ready.put("OK")
    stop.wait(10)
    held.release()


def test_two_phase_order(tmp_path: Path) -> None:
    manager = AuthorityLockManager(str(tmp_path / "locks"))
    specs = [
        LockSpec("object:z", EXCLUSIVE, 1),
        LockSpec("anchor:a", EXCLUSIVE, 0),
        LockSpec("object:a", EXCLUSIVE, 1),
        LockSpec("anchor:z", EXCLUSIVE, 0),
    ]
    held = manager.acquire(specs)
    try:
        assert held.acquisition_order == tuple(
            sorted(
                [(0, "anchor:a"), (0, "anchor:z"),
                 (1, "object:a"), (1, "object:z")]
            )
        )
    finally:
        held.release()


def test_shared_shared_compatible(tmp_path: Path) -> None:
    manager = AuthorityLockManager(str(tmp_path / "locks"))
    first = manager.acquire([LockSpec("anchor:x", SHARED, 0)])
    second = manager.acquire([LockSpec("anchor:x", SHARED, 0)])
    first.release()
    second.release()


def test_exclusive_blocks_shared(tmp_path: Path) -> None:
    manager = AuthorityLockManager(str(tmp_path / "locks"))
    held = manager.acquire([LockSpec("anchor:x", EXCLUSIVE, 0)])
    try:
        with pytest.raises(Conflict):
            manager.acquire([LockSpec("anchor:x", SHARED, 0)])
    finally:
        held.release()


def test_shared_blocks_exclusive(tmp_path: Path) -> None:
    manager = AuthorityLockManager(str(tmp_path / "locks"))
    held = manager.acquire([LockSpec("anchor:x", SHARED, 0)])
    try:
        with pytest.raises(Conflict):
            manager.acquire([LockSpec("anchor:x", EXCLUSIVE, 0)])
    finally:
        held.release()


def test_exclusive_exclusive_conflict(tmp_path: Path) -> None:
    manager = AuthorityLockManager(str(tmp_path / "locks"))
    held = manager.acquire([LockSpec("object:o", EXCLUSIVE, 1)])
    try:
        with pytest.raises(Conflict):
            manager.acquire([LockSpec("object:o", EXCLUSIVE, 1)])
    finally:
        held.release()


def test_dynamic_expansion_keeps_anchors(tmp_path: Path) -> None:
    manager = AuthorityLockManager(str(tmp_path / "locks"))
    held = manager.acquire([
        LockSpec("anchor:a", EXCLUSIVE, 0),
        LockSpec("object:o1", EXCLUSIVE, 1),
    ])
    try:
        restarted = held.extend([LockSpec("object:o2", EXCLUSIVE, 1)])
        assert restarted is False
        assert "anchor:a" in held.held_keys
        assert "object:o1" in held.held_keys
        assert "object:o2" in held.held_keys
        # A new anchor forces a full restart.
        restarted = held.extend([LockSpec("anchor:b", EXCLUSIVE, 0)])
        assert restarted is True
        assert "anchor:b" in held.held_keys
    finally:
        held.release()


def test_partial_failure_releases_acquired(tmp_path: Path) -> None:
    manager = AuthorityLockManager(str(tmp_path / "locks"))
    held = manager.acquire([LockSpec("anchor:a", EXCLUSIVE, 0)])
    try:
        with pytest.raises(Conflict):
            manager.acquire([
                LockSpec("anchor:a", EXCLUSIVE, 0),
                LockSpec("anchor:b", EXCLUSIVE, 0),
            ])
        # anchor:b must not remain locked.
        other = manager.acquire([LockSpec("anchor:b", EXCLUSIVE, 0)])
        other.release()
    finally:
        held.release()


def test_cross_process_exclusion(tmp_path: Path) -> None:
    lock_dir = str(tmp_path / "locks")
    manager = AuthorityLockManager(lock_dir)
    held = manager.acquire([LockSpec("anchor:shared", EXCLUSIVE, 0)])
    ctx = mp.get_context("spawn")
    ready = ctx.Queue()
    stop = ctx.Event()
    proc = ctx.Process(
        target=_worker_hold, args=(lock_dir, "anchor:shared", EXCLUSIVE, ready, stop)
    )
    proc.start()
    try:
        assert ready.get(timeout=10) == "ERROR:Conflict"
    finally:
        stop.set()
        proc.join(timeout=10)
        held.release()


def test_crash_releases_os_lock(tmp_path: Path) -> None:
    lock_dir = str(tmp_path / "locks")
    ctx = mp.get_context("spawn")
    ready = ctx.Queue()
    stop = ctx.Event()
    proc = ctx.Process(
        target=_worker_hold, args=(lock_dir, "anchor:crash", EXCLUSIVE, ready, stop)
    )
    proc.start()
    assert ready.get(timeout=10) == "OK"
    os.kill(proc.pid, 9)
    proc.join(timeout=10)
    manager = AuthorityLockManager(lock_dir)
    held = manager.acquire([LockSpec("anchor:crash", EXCLUSIVE, 0)])
    held.release()
