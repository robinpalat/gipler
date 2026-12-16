"""H-04: raíces históricas del intent frente a la configuración actual."""
from __future__ import annotations

import shutil
from pathlib import Path

from gipler_engine.contracts.commands import (
    OpenWorkspace,
    ReferenceChanges,
    UpdateReference,
)
from gipler_engine.contracts.dto import OperationIntentDTO
from gipler_engine.contracts.results import (
    RecoveryActionType,
    RecoveryExecutionState,
)
from gipler_engine.infrastructure.persistence.evidence_reader import (
    SqliteEvidenceSnapshotReader,
)

from tests.test_engine_recovery_execution import _command
from tests.test_engine_recovery_planning import _admissible, _cleanup_failure_scenario
from tests.test_engine_recovery_service import _rquery
from tests.test_engine_reconciliation_diagnosis import _latest_intent


def _intent_id(tmp_path: Path) -> str:
    return _latest_intent(tmp_path / "evidence.sqlite")


def _intent(tmp_path: Path, intent_id: str):
    reader = SqliteEvidenceSnapshotReader(str(tmp_path / "evidence.sqlite"))
    return reader.load_snapshot(intent_id).intent


def _move_reference(container, view, reference: Path) -> Path:
    moved = reference.parent / "reference-moved"
    shutil.move(str(reference), str(moved))
    workspace = container.facade.open_workspace(OpenWorkspace(view.workspace_id))
    container.facade.update_reference(UpdateReference(
        view.workspace_id,
        view.references[0].reference_id,
        workspace.revision_id,
        ReferenceChanges(analysis_root=str(moved)),
    ))
    return moved


def test_matching_roots_keep_destructive_actions_admissible(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent_id(tmp_path)
        intent = _intent(tmp_path, intent_id)
        assert intent.preconditions["source_root"] == str(master)
        assert intent.preconditions["destination_root"] == str(reference)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert plan.context.verified is True
        assert plan.context.historical_verified is True
        assert plan.context.historical_master_root == str(master)
        assert plan.context.historical_reference_root == str(reference)
        assert _admissible(plan, RecoveryActionType.REMOVE_STAGING)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_changed_workspace_roots_block_destructive_actions(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent_id(tmp_path)
        moved = _move_reference(container, view, reference)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, moved, intent_id=intent_id)
        )
        # La configuración actual coincide, pero no la procedencia histórica.
        assert plan.context.verified is True
        assert plan.context.historical_verified is False
        assert (
            "recorded by the interrupted execution"
            in plan.context.historical_error
        )
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT)
        remove = next(
            action for action in plan.actions
            if action.action_type is RecoveryActionType.REMOVE_STAGING
        )
        assert "recorded by the interrupted execution" in remove.reason
        # Las acciones no destructivas válidas siguen disponibles.
        assert (
            _admissible(plan, RecoveryActionType.KEEP_ARTIFACT)
            or _admissible(plan, RecoveryActionType.VERIFY_DESTINATION)
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_intent_without_roots_blocks_destructive_actions(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        container.evidence_store.begin_intent(OperationIntentDTO(
            intent_id="intent-no-roots",
            operation_id="op-no-roots",
            plan_id="plan-no-roots",
            reference_id=view.references[0].reference_id,
            relative_path="new.txt",
            operation_kind="COPY_NEW",
            revision_id="rev-no-roots",
        ))
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id="intent-no-roots")
        )
        assert plan.context.historical_verified is False
        assert "does not record" in plan.context.historical_error
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_ambiguous_direction_blocks_destructive_actions(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        container.evidence_store.begin_intent(OperationIntentDTO(
            intent_id="intent-no-direction",
            operation_id="op-no-direction",
            plan_id="plan-no-direction",
            reference_id=view.references[0].reference_id,
            relative_path="new.txt",
            operation_kind="COPY_NEW",
            revision_id="rev-no-direction",
            preconditions={
                "source_root": str(master),
                "destination_root": str(reference),
            },
        ))
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id="intent-no-direction")
        )
        assert plan.context.historical_verified is False
        assert "direction" in plan.context.historical_error
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_artifact_identity_mismatch_keeps_blocking(tmp_path: Path) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent_id(tmp_path)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        artifact = reference / action.target
        artifact.write_text("corrupted", encoding="utf-8")
        plan2 = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert plan2.context.historical_verified is True
        assert not _admissible(plan2, RecoveryActionType.REMOVE_STAGING)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_executor_rejects_when_context_changes_after_planning(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        intent_id = _intent_id(tmp_path)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        action = _admissible(plan, RecoveryActionType.REMOVE_STAGING)[0]
        moved = _move_reference(container, view, reference)
        result = container.facade.execute_recovery_action(
            _command(plan, action)
        )
        assert result.state in {
            RecoveryExecutionState.BLOCKED,
            RecoveryExecutionState.STALE,
        }
        # Nada se ha modificado físicamente.
        assert (moved / action.target).exists()
    finally:
        container.shutdown(timeout_seconds=1.0)
