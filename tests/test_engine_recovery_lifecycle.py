"""End-to-end recovery lifecycle consistency tests."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.results import (
    RecoveryActionType,
    RecoveryCondition,
    RecoveryExecutionState,
)

from tests.test_engine_publication_evidence import _intent
from tests.test_engine_recovery_execution import _command
from tests.test_engine_recovery_planning import (
    _admissible,
    _cleanup_failure_scenario,
)
from tests.test_engine_recovery_service import _rquery


def _restart(view, tmp_path: Path):
    return build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        view.workspace_id,
    )


def _phase_names(container, intent_id: str) -> list[str]:
    return [item.phase for item in container.evidence_store.load(intent_id)]


def _original_phases(container, intent_id: str) -> dict:
    return {
        item.phase: dict(item.data)
        for item in container.evidence_store.load(intent_id)
        if not item.phase.startswith("RECOVERY_")
    }


def test_lifecycle_remove_staging_is_fully_resolved_after_restart(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    intent_id = _intent(report)
    original = _original_phases(container, intent_id)
    try:
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state is RecoveryExecutionState.SUCCEEDED
        assert not (reference / action.target).exists()
        assert _original_phases(container, intent_id) == original
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = _restart(view, tmp_path)
    try:
        query = _rquery(view, master, reference, intent_id=intent_id)
        incident = restarted.facade.get_recovery_incident(query)
        assert incident.conditions == ()
        assert RecoveryCondition.RECOVERY_INCOMPLETE not in incident.conditions
        replanned = restarted.facade.plan_recovery_actions(query)
        assert not _admissible(replanned, RecoveryActionType.REMOVE_STAGING)
        assert _admissible(replanned, RecoveryActionType.NO_ACTION)
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_lifecycle_restore_is_resolved_without_repeating_restore(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    intent_id = _intent(report)
    original = _original_phases(container, intent_id)
    try:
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
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "old"
        assert artifact.exists()
        assert _original_phases(container, intent_id) == original
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = _restart(view, tmp_path)
    try:
        query = _rquery(view, master, reference, intent_id=intent_id)
        incident = restarted.facade.get_recovery_incident(query)
        assert RecoveryCondition.EVIDENCE_INCONSISTENT not in incident.conditions
        assert RecoveryCondition.ARTIFACT_RETAINED in incident.conditions
        assert RecoveryCondition.CLEANUP_UNCONFIRMED not in incident.conditions
        assert RecoveryCondition.RECOVERY_INCOMPLETE not in incident.conditions
        replanned = restarted.facade.plan_recovery_actions(query)
        assert not _admissible(
            replanned, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert _admissible(replanned, RecoveryActionType.KEEP_ARTIFACT)
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_lifecycle_failed_without_physical_change_does_not_block_forever(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    intent_id = _intent(report)
    try:
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        with patch.object(
            container.safe_publisher,
            "cleanup_artifact",
            return_value=(False, "simulated cleanup refusal"),
        ):
            result = container.facade.execute_recovery_action(
                _command(plan, action)
            )
        assert result.state is RecoveryExecutionState.FAILED
        assert result.physical_changed is False
        assert artifact.exists()
        result_phase = [
            item for item in container.evidence_store.load(intent_id)
            if item.phase == "RECOVERY_RESULT"
        ][-1]
        assert result_phase.data["physical_changed"] is False
        assert result_phase.data["after"]["artifact_present"] is True
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = _restart(view, tmp_path)
    try:
        query = _rquery(view, master, reference, intent_id=intent_id)
        incident = restarted.facade.get_recovery_incident(query)
        assert RecoveryCondition.RECOVERY_INCOMPLETE not in incident.conditions
        replanned = restarted.facade.plan_recovery_actions(query)
        assert _admissible(replanned, RecoveryActionType.REMOVE_STAGING)
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_lifecycle_reconciliation_required_blocks_destructive_replanning(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    intent_id = _intent(report)
    real_record = container.evidence_store.record_phase

    def failing_result(intent_id_value, phase, data):
        if phase == "RECOVERY_RESULT":
            raise RuntimeError("result evidence unavailable")
        return real_record(intent_id_value, phase, data)

    try:
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        with patch.object(
            container.evidence_store, "record_phase",
            side_effect=failing_result,
        ):
            result = container.facade.execute_recovery_action(
                _command(plan, action)
            )
        assert result.state is RecoveryExecutionState.RECONCILIATION_REQUIRED
        assert result.physical_changed is True
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = _restart(view, tmp_path)
    try:
        query = _rquery(view, master, reference, intent_id=intent_id)
        incident = restarted.facade.get_recovery_incident(query)
        assert RecoveryCondition.RECOVERY_INCOMPLETE in incident.conditions
        replanned = restarted.facade.plan_recovery_actions(query)
        assert not _admissible(replanned, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            replanned, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_lifecycle_interrupted_recovery_blocks_destructive_actions(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    intent_id = _intent(report)
    try:
        container.evidence_store.record_phase(intent_id, "RECOVERY_STARTED", {
            "action_id": "interrupted-restore",
            "action_type": "RESTORE_PREVIOUS_CONTENT",
            "plan_fingerprint": "interrupted",
        })
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = _restart(view, tmp_path)
    try:
        query = _rquery(view, master, reference, intent_id=intent_id)
        incident = restarted.facade.get_recovery_incident(query)
        assert RecoveryCondition.RECOVERY_INCOMPLETE in incident.conditions
        replanned = restarted.facade.plan_recovery_actions(query)
        assert not _admissible(
            replanned, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert not _admissible(replanned, RecoveryActionType.REMOVE_STAGING)
        assert _admissible(replanned, RecoveryActionType.MANUAL_REVIEW)
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_lifecycle_repeated_execution_adds_no_evidence_or_changes(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    intent_id = _intent(report)
    try:
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        command = _command(plan, action)
        first = container.facade.execute_recovery_action(command)
        assert first.state is RecoveryExecutionState.SUCCEEDED
        phases_after_first = _phase_names(container, intent_id)
        evidence_after_first = [
            (item.phase, item.data, item.created_at)
            for item in container.evidence_store.load(intent_id)
        ]
        second = container.facade.execute_recovery_action(command)
        assert second.state is RecoveryExecutionState.STALE
        assert second.physical_changed is False
        assert _phase_names(container, intent_id) == phases_after_first
        assert [
            (item.phase, item.data, item.created_at)
            for item in container.evidence_store.load(intent_id)
        ] == evidence_after_first
    finally:
        container.shutdown(timeout_seconds=1.0)



def test_lifecycle_exception_without_mutation_is_not_incomplete(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    intent_id = _intent(report)
    try:
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        with patch.object(
            container.safe_publisher,
            "cleanup_artifact",
            side_effect=OSError("simulated pre-mutation refusal"),
        ):
            result = container.facade.execute_recovery_action(
                _command(plan, action)
            )
        assert result.state is RecoveryExecutionState.FAILED
        assert result.physical_changed is False
        assert artifact.exists()
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = _restart(view, tmp_path)
    try:
        query = _rquery(view, master, reference, intent_id=intent_id)
        incident = restarted.facade.get_recovery_incident(query)
        assert RecoveryCondition.RECOVERY_INCOMPLETE not in incident.conditions
        replanned = restarted.facade.plan_recovery_actions(query)
        assert _admissible(replanned, RecoveryActionType.REMOVE_STAGING)
    finally:
        restarted.shutdown(timeout_seconds=1.0)
