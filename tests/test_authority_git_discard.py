"""Git worktree effects run under durable authority through the facade."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from gipler_engine.authority import (
    EXCLUSIVE,
    FILE,
    ScopeRequest,
    resolve_target,
)
from gipler_engine.contracts.errors import Blocked

from .test_authority_engine_integration import _engine_with_authority


def _latest_acquisition(authority_path: str, evidence_path: str):
    with sqlite3.connect(authority_path) as connection:
        acquisition = connection.execute(
            "SELECT state, creation_state, execution_id FROM acquisition "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    with sqlite3.connect(evidence_path) as connection:
        execution = connection.execute(
            "SELECT execution_id, state FROM file_execution "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    return acquisition, execution


def test_discard_runs_under_authority_and_releases(tmp_path: Path) -> None:
    container, _master, reference, _plan, authority_path = (
        _engine_with_authority(tmp_path, {"seed.txt": "seed"}, {})
    )
    try:
        target = reference / "git.txt"
        target.write_text("changed", encoding="utf-8")
        calls: list[str] = []

        def effect():
            calls.append("ran")
            target.write_text("base", encoding="utf-8")
            return "discarded"

        result = container.facade.discard_git_file(
            str(target), effect, description="git discard git.txt"
        )
        assert result == "discarded"
        assert calls == ["ran"]
        assert target.read_text(encoding="utf-8") == "base"
        acquisition, execution = _latest_acquisition(
            authority_path, str(tmp_path / "evidence.sqlite")
        )
        assert acquisition[0] == "RELEASED"
        assert acquisition[2]
        assert execution[1] == "COMPLETED"
    finally:
        container.shutdown(timeout_seconds=2.0)


def test_discard_conflict_blocks_before_effect(tmp_path: Path) -> None:
    container, _master, reference, _plan, _authority_path = (
        _engine_with_authority(tmp_path, {"seed.txt": "seed"}, {})
    )
    try:
        target = reference / "git.txt"
        target.write_text("changed", encoding="utf-8")
        service = container.facade.authority
        identity = resolve_target(str(target), FILE)
        blocker = service.acquire(
            [ScopeRequest(identity, EXCLUSIVE)], request_key="blocker"
        )
        service.begin_build(blocker)
        service.record_created(blocker, "blocker-execution")
        service.link(blocker, "blocker-execution")
        calls: list[str] = []
        try:
            with pytest.raises(Blocked):
                container.facade.discard_git_file(
                    str(target), lambda: calls.append("ran")
                )
            assert calls == []
            assert target.read_text(encoding="utf-8") == "changed"
        finally:
            blocker.abort()
    finally:
        container.shutdown(timeout_seconds=2.0)


def test_discard_effect_failure_keeps_recovery_authority(
    tmp_path: Path,
) -> None:
    container, _master, reference, _plan, authority_path = (
        _engine_with_authority(tmp_path, {"seed.txt": "seed"}, {})
    )
    try:
        target = reference / "git.txt"
        target.write_text("changed", encoding="utf-8")

        def effect():
            target.write_text("partial", encoding="utf-8")
            raise RuntimeError("git restore outcome unknown")

        with pytest.raises(RuntimeError):
            container.facade.discard_git_file(str(target), effect)
        acquisition, execution = _latest_acquisition(
            authority_path, str(tmp_path / "evidence.sqlite")
        )
        assert acquisition[0] == "RECOVERY_REQUIRED"
        assert execution[1] == "RECONCILIATION_REQUIRED"
        # A later effect on the same resource is fail-closed.
        with pytest.raises(Blocked):
            container.facade.discard_git_file(
                str(target), lambda: "never"
            )
    finally:
        container.shutdown(timeout_seconds=2.0)
