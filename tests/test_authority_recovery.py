"""Recovery physical effects run under durable authority leases."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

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
from gipler_engine.contracts.results import (
    RecoveryActionType,
    RecoveryExecutionState,
)

from .test_engine_recovery_execution import _command
from .test_engine_recovery_planning import (
    _admissible,
    _cleanup_failure_scenario,
)
from .test_engine_publication_evidence import _intent
from .test_engine_recovery_service import _rquery


def _attach_authority(container, tmp_path: Path):
    database = str(tmp_path / "authority" / "recovery-authority.sqlite3")
    store = AuthorityStore(database)
    locks = AuthorityLockManager(str(tmp_path / "authority" / "locks"))
    service = AuthorityService(store, locks)
    container.authority = service
    container.facade.authority = service
    container.recovery_executor.authority = service
    return service, database


def _plan(container, view, master, reference, report):
    intent_id = _intent(report)
    plan = container.facade.plan_recovery_actions(
        _rquery(view, master, reference, intent_id=intent_id)
    )
    return plan


def _acquisition_states(database: str):
    with sqlite3.connect(database) as connection:
        return connection.execute(
            "SELECT state FROM acquisition ORDER BY rowid"
        ).fetchall()


def test_remove_staging_runs_under_authority(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, view, master, reference, report)
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        assert artifact.exists()
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.SUCCEEDED
        assert not artifact.exists()
        assert any(state[0] == "RELEASED" for state in _acquisition_states(database))
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_remove_staging_conflict_blocks_effect(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    service, _database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, view, master, reference, report)
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        identity = resolve_target(str(artifact), FILE)
        blocker = service.acquire(
            [ScopeRequest(identity, EXCLUSIVE)], request_key="recovery-blocker"
        )
        service.begin_build(blocker)
        service.record_created(blocker, "recovery-blocker-execution")
        service.link(blocker, "recovery-blocker-execution")
        try:
            result = container.facade.execute_recovery_action(
                _command(plan, action)
            )
            assert result.state is RecoveryExecutionState.BLOCKED
            assert artifact.exists()
        finally:
            blocker.abort()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_remove_staging_uncertain_keeps_recovery_authority(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, view, master, reference, report)
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        publisher = container.recovery_executor.publisher
        real_cleanup = publisher.cleanup_artifact

        def flaky_cleanup(*args, **kwargs):
            real_cleanup(*args, **kwargs)
            raise OSError("cleanup durability unknown")

        with patch.object(
            publisher, "cleanup_artifact", side_effect=flaky_cleanup
        ):
            result = container.facade.execute_recovery_action(
                _command(plan, action)
            )
        assert result.state is RecoveryExecutionState.RECONCILIATION_REQUIRED
        assert not artifact.exists()
        assert any(
            state[0] == "RECOVERY_REQUIRED"
            for state in _acquisition_states(database)
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_restore_previous_runs_under_authority(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, view, master, reference, report)
        actions = _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert actions
        action = actions[0]
        destination = reference / "replace.txt"
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.SUCCEEDED
        assert destination.read_text(encoding="utf-8") == "old"
        assert any(state[0] == "RELEASED" for state in _acquisition_states(database))
    finally:
        container.shutdown(timeout_seconds=1.0)
