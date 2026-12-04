"""Lifecycle and recovery tests for the durable authority subsystem (B2)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from gipler_engine.authority import (
    EXCLUSIVE,
    FILE,
    AuthorityLockManager,
    AuthorityService,
    AuthorityStore,
    ScopeRequest,
    resolve_target,
)
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.errors import Conflict


def _build(tmp_path: Path, name: str, authority_path: str):
    config_root = tmp_path / f"config-{name}"
    evidence = tmp_path / f"evidence-{name}.sqlite3"
    return build_engine(
        str(config_root), str(evidence), authority_path=authority_path
    )


def test_container_closes_authority_on_shutdown(tmp_path: Path) -> None:
    authority_path = str(tmp_path / "authority" / "resource-authority.sqlite3")
    container = _build(tmp_path, "a", authority_path)
    assert container.authority is not None
    assert container.authority.store.schema_version == 1
    report = container.shutdown(timeout_seconds=2.0)
    assert report.clean
    with pytest.raises(RuntimeError):
        _ = container.authority.store.schema_version
    # Idempotent shutdown must not fail after the store is closed.
    assert container.shutdown(timeout_seconds=2.0).clean


def test_independent_containers_share_authority_database(tmp_path: Path) -> None:
    authority_path = str(tmp_path / "authority" / "resource-authority.sqlite3")
    first = _build(tmp_path, "one", authority_path)
    second = _build(tmp_path, "two", authority_path)
    try:
        assert first.authority is not None
        assert second.authority is not None
        assert first.shutdown(timeout_seconds=2.0).clean
        # Closing one connection must not break the other.
        assert second.authority.store.schema_version == 1
    finally:
        second.shutdown(timeout_seconds=2.0)


def test_authority_enabled_via_environment(tmp_path: Path, monkeypatch) -> None:
    authority_path = str(tmp_path / "env-authority" / "a.sqlite3")
    monkeypatch.setenv("GIPLER_AUTHORITY_DB", authority_path)
    container = build_engine(
        str(tmp_path / "config-env"), str(tmp_path / "evidence-env.sqlite3")
    )
    try:
        assert container.authority is not None
        assert container.authority.store.schema_version == 1
    finally:
        container.shutdown(timeout_seconds=2.0)


def test_recovery_required_blocks_new_acquisition(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_text("x", encoding="utf-8")
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="owner-a")
    try:
        ident = resolve_target(str(target), FILE)
        acquisition = service.acquire(
            [ScopeRequest(ident, EXCLUSIVE)], request_key="r-a"
        )
        service.begin_build(acquisition)
        service.record_created(acquisition, "exec-a")
        service.link(acquisition, "exec-a")
        acquisition.mark_recovery("simulated uncertain outcome")
        assert store.get_acquisition(
            acquisition.acquisition_id
        )["state"] == "RECOVERY_REQUIRED"
        other = AuthorityService(store, locker, process_instance_id="owner-b")
        with pytest.raises(Conflict):
            other.acquire(
                [ScopeRequest(ident, EXCLUSIVE)], request_key="r-b"
            )
    finally:
        store.close()


def test_tree_operations_are_converged_under_authority(tmp_path: Path) -> None:
    from gipler_engine.contracts.commands import StartTreeOperation
    from gipler_engine.contracts.errors import NotFound

    authority_path = str(tmp_path / "authority" / "resource-authority.sqlite3")
    container = _build(tmp_path, "tree", authority_path)
    try:
        assert container.authority is not None
        # The old convergence barrier is gone: a missing plan fails as missing,
        # not as "tree is not converged onto durable authority".
        with pytest.raises(NotFound):
            container.facade.start_tree_operation(StartTreeOperation("missing"))
    finally:
        container.shutdown(timeout_seconds=2.0)
