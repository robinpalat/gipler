"""H-01: recuperación de ejecuciones abandonadas con prueba de propietario muerto."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.dto import FileExecutionRecordDTO
from gipler_engine.contracts.errors import Blocked, Conflict

from tests.test_engine_operations_execution import _workspace_container


def _dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _tree_digest(root: Path) -> dict[str, str]:
    digest = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest[str(path.relative_to(root))] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return digest


def _blocking_record(
    container, view, *, instance_id: str, pid: int,
    state: str = "ACTIVE", execution_id: str | None = None,
) -> FileExecutionRecordDTO:
    store = container.evidence_store
    store.register_process_instance(instance_id, process_id=pid)
    return store.create_file_execution(FileExecutionRecordDTO(
        execution_id=execution_id or f"exec-{instance_id}",
        process_instance_id=instance_id,
        plan_id="plan-recovery-test",
        workspace_id=view.workspace_id,
        reference_id=view.references[0].reference_id,
        state=state,
    ))


@pytest.mark.parametrize("state", ["ACTIVE", "CANCELLING"])
def test_dead_owner_can_be_recovered(tmp_path: Path, state: str) -> None:
    container, view, _reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {"keep.txt": "keep"},
    )
    try:
        dead = _dead_pid()
        record = _blocking_record(
            container, view, instance_id=f"dead-owner-{state}",
            pid=dead, state=state,
        )
        before_master = _tree_digest(master)
        before_reference = _tree_digest(reference)

        assessment = container.facade.assess_execution_recovery(
            record.execution_id
        )
        assert assessment.recoverable is True
        assert assessment.reason == "owner process is no longer active"

        recovered = container.facade.recover_abandoned_execution(
            record.execution_id
        )
        assert recovered.state == "RECONCILIATION_REQUIRED"
        assert record.execution_id not in {
            item.execution_id
            for item in container.facade.list_unresolved_executions()
        }
        # No se modificaron archivos ni se liberaron bloqueos físicos.
        assert _tree_digest(master) == before_master
        assert _tree_digest(reference) == before_reference
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_live_owner_is_not_recoverable(tmp_path: Path) -> None:
    container, view, _reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        record = _blocking_record(
            container, view, instance_id="live-owner", pid=os.getpid(),
        )
        assessment = container.facade.assess_execution_recovery(
            record.execution_id
        )
        assert assessment.recoverable is False
        assert "still active" in assessment.reason
        with pytest.raises(Blocked):
            container.facade.recover_abandoned_execution(record.execution_id)
        assert container.evidence_store.get_file_execution(
            record.execution_id
        ).state == "ACTIVE"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_zero_pid_is_not_recoverable(tmp_path: Path) -> None:
    container, view, _reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        record = _blocking_record(
            container, view, instance_id="no-pid", pid=0,
        )
        assessment = container.facade.assess_execution_recovery(
            record.execution_id
        )
        assert assessment.recoverable is False
        assert "liveness cannot be proven" in assessment.reason
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_permission_error_keeps_the_block(tmp_path: Path) -> None:
    container, view, _reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        record = _blocking_record(
            container, view, instance_id="unreadable-owner", pid=4321,
        )
        with patch(
            "gipler_engine.application.facade.os.kill",
            side_effect=PermissionError,
        ):
            assessment = container.facade.assess_execution_recovery(
                record.execution_id
            )
        assert assessment.recoverable is False
        assert "still active" in assessment.reason
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unverifiable_storage_keeps_the_block(tmp_path: Path) -> None:
    container, view, _reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        record = _blocking_record(
            container, view, instance_id="network-owner", pid=_dead_pid(),
        )
        with patch(
            "gipler_engine.application.facade._journal_filesystem_type",
            return_value="nfs",
        ):
            assessment = container.facade.assess_execution_recovery(
                record.execution_id
            )
        assert assessment.recoverable is False
        assert "cannot be verified as local" in assessment.reason
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_second_recoverer_loses(tmp_path: Path) -> None:
    container, view, _reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    second = None
    try:
        record = _blocking_record(
            container, view, instance_id="shared-owner", pid=_dead_pid(),
        )
        second = build_engine(
            str(tmp_path / "config"),
            str(tmp_path / "evidence.sqlite"),
            view.workspace_id,
        )
        # Ambos procesos observan la ejecución como recuperable...
        assert container.facade.assess_execution_recovery(
            record.execution_id
        ).recoverable
        assert second.facade.assess_execution_recovery(
            record.execution_id
        ).recoverable
        # ...pero sólo uno gana la transición.
        container.facade.recover_abandoned_execution(record.execution_id)
        with pytest.raises(Conflict):
            second.facade.recover_abandoned_execution(record.execution_id)
    finally:
        if second is not None:
            second.shutdown(timeout_seconds=1.0)
        container.shutdown(timeout_seconds=1.0)


def test_takeover_persists_after_restart(tmp_path: Path) -> None:
    container, view, _reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        record = _blocking_record(
            container, view, instance_id="restart-owner", pid=_dead_pid(),
        )
        container.facade.recover_abandoned_execution(record.execution_id)
    finally:
        container.shutdown(timeout_seconds=1.0)
    restarted = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        view.workspace_id,
    )
    try:
        assert restarted.evidence_store.get_file_execution(
            record.execution_id
        ).state == "RECONCILIATION_REQUIRED"
        assert restarted.facade.assess_execution_recovery(
            record.execution_id
        ).recoverable is False
    finally:
        restarted.shutdown(timeout_seconds=1.0)


@pytest.mark.parametrize("state", ["UNKNOWN", "INTERRUPTED"])
def test_unknown_and_interrupted_stay_blocked(tmp_path: Path, state: str) -> None:
    container, view, _reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        record = _blocking_record(
            container, view, instance_id=f"historical-{state}",
            pid=_dead_pid(), state=state,
        )
        assessment = container.facade.assess_execution_recovery(
            record.execution_id
        )
        assert assessment.recoverable is False
        assert "manual review" in assessment.reason
        with pytest.raises(Conflict):
            container.facade.recover_abandoned_execution(record.execution_id)
        assert record.execution_id in {
            item.execution_id
            for item in container.facade.list_unresolved_executions()
        }
    finally:
        container.shutdown(timeout_seconds=1.0)
