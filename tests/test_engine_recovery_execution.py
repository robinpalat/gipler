"""Controlled recovery action execution tests."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from gipler_engine.contracts.commands import ExecuteRecoveryAction
from gipler_engine.contracts.results import (
    RecoveryActionType,
    RecoveryExecutionState,
)

from tests.test_engine_publication_evidence import (
    _execute,
    _intent,
    _latest_intent,
)
from tests.test_engine_reconciliation_diagnosis import _prepare
from tests.test_engine_recovery_planning import (
    _admissible,
    _cleanup_failure_scenario,
)
from tests.test_engine_recovery_service import _rquery


def _command(plan, action, *, workspace=None, master=None, reference=None,
             confirmation=None):
    return ExecuteRecoveryAction(
        plan=plan,
        action_id=action.action_id,
        confirmation=(
            action.action_id if confirmation is None else confirmation
        ),
        workspace_id=plan.context.workspace_id if workspace is None else workspace,
        master_root=plan.context.master_root if master is None else master,
        reference_root=(
            plan.context.reference_root if reference is None else reference
        ),
    )


def _phases(container, intent_id: str) -> list[str]:
    return [phase.phase for phase in container.evidence_store.load(intent_id)]


def test_remove_staging_success(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        assert artifact.exists()
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.SUCCEEDED
        assert result.physical_changed is True
        assert result.evidence_recorded is True
        assert not artifact.exists()
        assert "RECOVERY_STARTED" in _phases(container, intent_id)
        assert "RECOVERY_RESULT" in _phases(container, intent_id)
        result_phase = [
            item for item in container.evidence_store.load(intent_id)
            if item.phase == "RECOVERY_RESULT"
        ][-1]
        assert result_phase.data["state"] == "SUCCEEDED"
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert incident.conditions == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_remove_staging_rejects_changed_hash(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        artifact.write_text("changed", encoding="utf-8")
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.STALE
        assert artifact.exists()
        assert "RECOVERY_RESULT" not in _phases(container, intent_id)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_remove_staging_rejects_changed_identity(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        replacement = reference / "replacement.tmp"
        replacement.write_bytes(artifact.read_bytes())
        os.replace(replacement, artifact)
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.STALE
        assert artifact.exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_restore_previous_content_success(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )[0]
        artifact = reference / action.target
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.SUCCEEDED
        assert result.physical_changed is True
        assert result.evidence_recorded is True
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "old"
        assert artifact.exists()
        phases = _phases(container, intent_id)
        assert "RECOVERY_STARTED" in phases
        assert "RECOVERY_PUBLISHED" in phases
        assert "RECOVERY_RESULT" in phases
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not any(
            item.value == "EVIDENCE_INCONSISTENT"
            for item in incident.conditions
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_restore_rejects_external_destination_change(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )[0]
        (reference / "replace.txt").write_text("external", encoding="utf-8")
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.STALE
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "external"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_restore_rejects_artifact_change(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )[0]
        artifact = reference / action.target
        artifact.write_text("changed", encoding="utf-8")
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.STALE
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "master"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_obsolete_plan_is_rejected(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        intent_id = _intent(report)
        query = _rquery(view, master, reference, intent_id=intent_id)
        plan = container.facade.plan_recovery_actions(query)
        action = _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )[0]
        (reference / "replace.txt").write_text("external", encoding="utf-8")
        obsolete = container.facade.validate_recovery_action_plan(plan, query)
        result = container.facade.execute_recovery_action(
            _command(obsolete, action)
        )
        assert result.state is RecoveryExecutionState.STALE
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_context_must_match_plan(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        result = container.facade.execute_recovery_action(
            _command(plan, action, reference=str(master))
        )
        assert result.state is RecoveryExecutionState.BLOCKED
        assert (reference / action.target).exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_persist_failure_after_remove_requires_reconciliation(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        real_record = container.evidence_store.record_phase

        def failing_record(intent_id_value, phase, data):
            if phase == "RECOVERY_RESULT":
                raise RuntimeError("result journal unavailable")
            return real_record(intent_id_value, phase, data)

        with patch.object(
            container.evidence_store, "record_phase", side_effect=failing_record
        ):
            result = container.facade.execute_recovery_action(
                _command(plan, action)
            )
        assert result.state is RecoveryExecutionState.RECONCILIATION_REQUIRED
        assert result.physical_changed is True
        assert result.evidence_recorded is False
        assert not (reference / action.target).exists()
        phases = _phases(container, intent_id)
        assert "RECOVERY_STARTED" in phases
        assert "RECOVERY_RESULT" not in phases
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert any(
            item.value == "RECOVERY_INCOMPLETE" for item in incident.conditions
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_restore_published_evidence_failure_keeps_artifacts(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )[0]
        artifact = reference / action.target
        real_record = container.evidence_store.record_phase

        def failing_record(intent_id_value, phase, data):
            if phase == "RECOVERY_PUBLISHED":
                raise RuntimeError("publication evidence unavailable")
            return real_record(intent_id_value, phase, data)

        with patch.object(
            container.evidence_store, "record_phase", side_effect=failing_record
        ):
            result = container.facade.execute_recovery_action(
                _command(plan, action)
            )
        assert result.state is RecoveryExecutionState.RECONCILIATION_REQUIRED
        assert result.physical_changed is True
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "old"
        assert artifact.exists()
        phases = _phases(container, intent_id)
        assert "RECOVERY_STARTED" in phases
        assert "RECOVERY_PUBLISHED" not in phases
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_symlink_artifact_is_not_removed(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        outside = tmp_path / "outside"
        outside.write_text("outside", encoding="utf-8")
        artifact.unlink()
        artifact.symlink_to(outside)
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.STALE
        assert artifact.is_symlink()
        assert outside.read_text(encoding="utf-8") == "outside"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_previous_content_action_is_rejected(tmp_path: Path) -> None:
    container, view, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        # Run a clean operation first so the plan has a rejected restore action.
        _execute(container, plan, master, reference)
        intent_id = _latest_intent(tmp_path / "evidence.sqlite")
        recovery_plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = next(
            item for item in recovery_plan.actions
            if item.action_type is RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        result = container.facade.execute_recovery_action(
            _command(recovery_plan, action)
        )
        assert result.state is RecoveryExecutionState.BLOCKED
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_repeated_action_is_stale(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        command = _command(plan, action)
        first = container.facade.execute_recovery_action(command)
        assert first.state is RecoveryExecutionState.SUCCEEDED
        second = container.facade.execute_recovery_action(command)
        assert second.state is RecoveryExecutionState.STALE
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_executor_rejects_unconfirmed_action(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        result = container.facade.execute_recovery_action(
            _command(plan, action, confirmation="not-the-action")
        )
        assert result.state is RecoveryExecutionState.BLOCKED
        assert (reference / action.target).exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_executor_rejects_action_not_in_plan(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent(report)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        result = container.facade.execute_recovery_action(
            ExecuteRecoveryAction(
                plan=plan,
                action_id="invented-action",
                confirmation="invented-action",
                workspace_id=plan.context.workspace_id,
                master_root=plan.context.master_root,
                reference_root=plan.context.reference_root,
            )
        )
        assert result.state is RecoveryExecutionState.BLOCKED
        assert (reference / action.target).exists()
    finally:
        container.shutdown(timeout_seconds=1.0)



def test_incomplete_recovery_start_suppresses_destructive_actions(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        intent_id = _intent(report)
        container.evidence_store.record_phase(intent_id, "RECOVERY_STARTED", {
            "action_id": "simulated-crash",
            "action_type": "RESTORE_PREVIOUS_CONTENT",
            "plan_fingerprint": "simulated",
            "started_at": "simulated",
        })
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert any(
            item.value == "RECOVERY_INCOMPLETE" for item in incident.conditions
        )
    finally:
        container.shutdown(timeout_seconds=1.0)
