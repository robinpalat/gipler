"""End-to-end integration: facade operations gated by durable authority."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    PreparePlan,
    ReferenceDraft,
    StartOperation,
)
from gipler_engine.domain.operations.plan import OperationAuthorizationState
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)

from .test_engine_operations_execution import _analyze, _authorize


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _engine_with_authority(tmp_path: Path, master_files, reference_files):
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    for relative, content in master_files.items():
        _write(master / relative, content)
    for relative, content in reference_files.items():
        _write(reference / relative, content)
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    service = WorkspaceService(store)
    view = service.create_workspace(CreateWorkspace(
        "WS",
        str(master),
        ReferenceDraft(
            "R",
            str(reference),
            sync_destination=str(reference),
            capabilities=("destination", "sync"),
        ),
    ))
    reference_id = view.references[0].reference_id
    authority_path = str(tmp_path / "authority" / "resource-authority.sqlite3")
    container = build_engine(
        str(config),
        str(tmp_path / "evidence.sqlite"),
        view.workspace_id,
        authority_path=authority_path,
    )
    result = _analyze(container, view, reference_id)
    plan = container.facade.prepare_operation_plan(PreparePlan(
        reference_id, (), result.revision_id,
        workspace_id=view.workspace_id, analysis_id=result.analysis_id,
    ))
    return container, master, reference, plan, authority_path


def test_facade_operation_is_gated_and_published(tmp_path: Path) -> None:
    container, master, reference, plan, authority_path = _engine_with_authority(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        assert container.facade.authority is not None
        _authorize(container, plan)
        handle = container.facade.start_operation(StartOperation(plan.plan_id))
        deadline = time.monotonic() + 10.0
        status = container.facade.get_operation_status(handle.operation_id)
        while time.monotonic() < deadline and status.state.value in {
            "READY", "EXECUTING",
        }:
            time.sleep(0.01)
            status = container.facade.get_operation_status(handle.operation_id)
        assert status.state.value == "COMPLETED"
        assert status.code == "SUCCEEDED"
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        # The durable authority recorded an acquisition and released it. The
        # worker closes the guard right after persisting the terminal, so poll
        # briefly instead of assuming ordering.
        rows = []
        release_deadline = time.monotonic() + 5.0
        while time.monotonic() < release_deadline:
            with sqlite3.connect(authority_path) as connection:
                rows = connection.execute(
                    "SELECT state, creation_state, execution_id FROM acquisition"
                ).fetchall()
            if any(row[0] == "RELEASED" for row in rows):
                break
            time.sleep(0.02)
        assert rows
        assert any(row[0] == "RELEASED" for row in rows)
        assert any(row[2] for row in rows)
        # The reserved absent target was bound to the created object.
        with sqlite3.connect(authority_path) as connection:
            resource = connection.execute(
                "SELECT object_id, retired_at FROM resource "
                "WHERE canonical_path = ?",
                (str(reference / "new.txt"),),
            ).fetchone()
        assert resource is not None
        assert resource[0] is not None
        assert resource[1] is None
    finally:
        container.shutdown(timeout_seconds=2.0)


def test_facade_replace_rotates_generation(tmp_path: Path) -> None:
    container, master, reference, plan, authority_path = _engine_with_authority(
        tmp_path, {"modified.txt": "master"}, {"modified.txt": "old"}
    )
    try:
        _authorize(container, plan)
        handle = container.facade.start_operation(StartOperation(plan.plan_id))
        deadline = time.monotonic() + 10.0
        status = container.facade.get_operation_status(handle.operation_id)
        while time.monotonic() < deadline and status.state.value in {
            "READY", "EXECUTING",
        }:
            time.sleep(0.01)
            status = container.facade.get_operation_status(handle.operation_id)
        assert status.state.value == "COMPLETED"
        assert (reference / "modified.txt").read_text(encoding="utf-8") == "master"
        with sqlite3.connect(authority_path) as connection:
            events = connection.execute(
                "SELECT event_type FROM authority_event WHERE event_type = 'REPLACED'"
            ).fetchall()
        assert events
        # The resource now points at the current object and is bound.
        current_inode = (reference / "modified.txt").stat().st_ino
        with sqlite3.connect(authority_path) as connection:
            row = connection.execute(
                "SELECT object_id, retired_at FROM resource WHERE canonical_path = ?",
                (str(reference / "modified.txt"),),
            ).fetchone()
        assert row is not None and row[1] is None
        assert int(row[0]) == int(current_inode)
    finally:
        container.shutdown(timeout_seconds=2.0)


def test_facade_blocks_when_authority_scope_unavailable(tmp_path: Path) -> None:
    """An unleased competing acquisition blocks a second operation start."""
    container, master, reference, plan, authority_path = _engine_with_authority(
        tmp_path, {"a.txt": "a", "b.txt": "b"}, {}
    )
    try:
        _authorize(container, plan)
        # Hold the destination of one operation through an independent owner.
        from gipler_engine.authority import (
            AuthorityLockManager, AuthorityService, AuthorityStore, ScopeRequest,
            resolve_target, EXCLUSIVE,
        )
        store = AuthorityStore(authority_path)
        locker = AuthorityLockManager(str(Path(authority_path).parent / "locks"))
        other = AuthorityService(store, locker, process_instance_id="competitor")
        held_ident = resolve_target(str(reference / "a.txt"))
        held = other.acquire([ScopeRequest(held_ident, EXCLUSIVE)],
                             request_key="competitor-hold")
        other.begin_build(held)
        other.record_created(held, "competitor-exec")
        other.link(held, "competitor-exec")
        try:
            assert container.facade.authority is not None
            try:
                container.facade.start_operation(StartOperation(plan.plan_id))
                started = True
            except Exception:
                started = False
            # The competing holder must prevent the start (or, if it somehow
            # started, the barrier must prevent publication).
            assert started is False
            assert not (reference / "a.txt").exists()
            assert not (reference / "b.txt").exists()
        finally:
            held.close()
            store.close()
    finally:
        container.shutdown(timeout_seconds=2.0)


def test_uncertain_terminal_keeps_authority_for_recovery(tmp_path: Path) -> None:
    import pytest
    from unittest.mock import patch

    container, master, reference, plan, authority_path = _engine_with_authority(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _authorize(container, plan)
        with patch.object(
            container.evidence_store,
            "update_file_execution",
            side_effect=RuntimeError("durable terminal failed"),
        ):
            handle = container.facade.start_operation(StartOperation(plan.plan_id))
            deadline = time.monotonic() + 10.0
            status = container.facade.get_operation_status(handle.operation_id)
            while time.monotonic() < deadline and status.state.value in {
                "READY", "EXECUTING",
            }:
                time.sleep(0.01)
                status = container.facade.get_operation_status(handle.operation_id)
            assert status.state.value in {"UNKNOWN", "FAILED"}
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        # The physical publication happened, but authority must remain
        # durable for recovery and must not be released.
        rows = []
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            with sqlite3.connect(authority_path) as connection:
                rows = connection.execute(
                    "SELECT state FROM acquisition"
                ).fetchall()
            if any(row[0] == "RECOVERY_REQUIRED" for row in rows):
                break
            time.sleep(0.02)
        assert any(row[0] == "RECOVERY_REQUIRED" for row in rows)
        assert all(row[0] != "RELEASED" for row in rows)
        # No re-execution / no second authority while unresolved.
        with pytest.raises(Exception):
            container.facade.start_operation(StartOperation(plan.plan_id))
    finally:
        container.shutdown(timeout_seconds=2.0)


def test_direct_execution_without_guard_is_blocked(tmp_path: Path) -> None:
    from gipler_engine.contracts.errors import Blocked

    container, master, reference, plan, _authority_path = _engine_with_authority(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _authorize(container, plan)
        with pytest.raises(Blocked) as excinfo:
            container.execution.execute(
                plan.plan_id, str(master), str(reference)
            )
        assert excinfo.value.code == "AUTHORITY_GUARD_REQUIRED"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=2.0)
