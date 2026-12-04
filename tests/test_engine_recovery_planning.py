"""Recovery action assessment and planning tests."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.queries import RecoveryIncidentQuery
from gipler_engine.contracts.results import (
    ItemResultStatus,
    RecoveryActionType,
    RecoveryPlanState,
)

from tests.test_engine_reconciliation_diagnosis import _prepare, _snapshot
from tests.test_engine_publication_evidence import _execute, _intent, _latest_intent
from tests.test_engine_recovery_service import (
    _artifact_data,
    _new_intent,
    _rquery,
)


def _actions(plan, action_type: RecoveryActionType):
    return tuple(
        item for item in plan.actions if item.action_type is action_type
    )


def _admissible(plan, action_type: RecoveryActionType):
    return tuple(item for item in _actions(plan, action_type) if item.admissible)


def _cleanup_failure_scenario(tmp_path: Path, replace: bool):
    if replace:
        container, view, master, reference, workspace_plan, _ = _prepare(
            tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
        )
    else:
        container, view, master, reference, workspace_plan, _ = _prepare(
            tmp_path, {"new.txt": "new"}, {}
        )
    real_unlink = os.unlink

    def failing_unlink(path):
        if ".gipler-publish-" in os.path.basename(str(path)):
            raise OSError("cleanup blocked")
        return real_unlink(path)

    with patch("os.unlink", side_effect=failing_unlink):
        report = _execute(container, workspace_plan, master, reference)
    return container, view, master, reference, report


def test_normal_success_plan_has_no_destructive_action(tmp_path: Path) -> None:
    container, view, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _execute(container, plan, master, reference)
        intent_id = _latest_intent(tmp_path / "evidence.sqlite")
        recovery_plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert recovery_plan.state is RecoveryPlanState.PROPOSED
        assert recovery_plan.execution_authorized is False
        assert _admissible(recovery_plan, RecoveryActionType.NO_ACTION)
        assert not _admissible(
            recovery_plan, RecoveryActionType.REMOVE_STAGING
        )
        assert not _admissible(
            recovery_plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_pending_publication_plane_rejects_destructive_actions(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        recovery_plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert _admissible(
            recovery_plan, RecoveryActionType.MANUAL_REVIEW
        )
        assert not _admissible(
            recovery_plan, RecoveryActionType.REMOVE_STAGING
        )
        assert not _admissible(
            recovery_plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert _admissible(
            recovery_plan, RecoveryActionType.VERIFY_DESTINATION
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replace_retained_previous_content_allows_restore_and_keep(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=_intent(report))
        )
        assert _admissible(plan, RecoveryActionType.KEEP_ARTIFACT)
        assert _admissible(plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT)
        assert _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert _admissible(plan, RecoveryActionType.MANUAL_REVIEW)
        assert len(plan.actions) >= 5
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_rollback_unsafe_actions_are_not_destructive(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.record_phase(intent_id, "PUBLISHED", {
            "publication_reached": True,
            "publication_kind": "REPLACE_MODIFIED",
            "verified": False,
            "durability": "uncertain",
            "cleanup_eligible": False,
            "artifact_name": "",
            "artifact_preserved": False,
            "rollback_state": "UNSAFE",
        })
        container.evidence_store.mark_uncertain(intent_id, "unsafe")
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert _admissible(plan, RecoveryActionType.MANUAL_REVIEW)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_artifact_rejects_remove_and_restore(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.record_phase(intent_id, "ARTIFACT_RESERVED", {
            "artifact_name": ".gipler-publish-missing.tmp",
            "artifact_role": "PREVIOUS_CONTENT",
            "artifact_expected_hash": "a" * 64,
            "artifact_staging_hash": "b" * 64,
            "artifact_identity": {},
            "association_state": "RESERVED",
            "publication_reached": False,
        })
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert _admissible(plan, RecoveryActionType.MANUAL_REVIEW)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_divergent_artifact_hash_rejects_actions(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        name = ".gipler-publish-diverge.tmp"
        artifact, path = _artifact_data(reference, name, "old")
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        artifact["intent_id"] = intent_id
        container.evidence_store.record_phase(
            intent_id, "ARTIFACT_RESERVED", artifact
        )
        path.write_text("changed", encoding="utf-8")
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert _admissible(plan, RecoveryActionType.KEEP_ARTIFACT)
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_divergent_artifact_identity_rejects_actions(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        name = ".gipler-publish-identity.tmp"
        artifact, path = _artifact_data(reference, name, "old")
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        artifact["intent_id"] = intent_id
        container.evidence_store.record_phase(
            intent_id, "ARTIFACT_RESERVED", artifact
        )
        replacement = reference / ".replacement.tmp"
        replacement.write_text("old", encoding="utf-8")
        os.replace(replacement, path)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_external_destination_change_rejects_restore(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        (reference / "replace.txt").write_text("external", encoding="utf-8")
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=_intent(report))
        )
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unverified_context_rejects_destructive_actions(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        query = _rquery(
            view, master, reference, intent_id=_intent(report),
            workspace_id="",
        )
        plan = container.facade.plan_recovery_actions(query)
        assert plan.context.verified is False
        assert _admissible(plan, RecoveryActionType.VERIFY_DESTINATION)
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_contradictory_context_rejects_destructive_actions(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        plan = container.facade.plan_recovery_actions(
            RecoveryIncidentQuery(
                intent_id=intent_id,
                workspace_id=view.workspace_id,
                master_root=str(master),
                reference_root=str(master),
            )
        )
        assert plan.context.error
        assert not _admissible(plan, RecoveryActionType.VERIFY_DESTINATION)
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_other_workspace_context_is_not_accepted(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    container, view, master, reference, _, _ = _prepare(
        tmp_path / "one", {"new.txt": "new"}, {}
    )
    other, other_view, other_master, other_reference, _, _ = _prepare(
        tmp_path / "two", {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        plan = container.facade.plan_recovery_actions(RecoveryIncidentQuery(
            intent_id=intent_id,
            workspace_id=view.workspace_id,
            master_root=str(other_master),
            reference_root=str(other_reference),
        ))
        assert plan.context.error
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        other.shutdown(timeout_seconds=1.0)
        container.shutdown(timeout_seconds=1.0)


def test_safe_staging_can_be_removed(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=False
    )
    try:
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=_intent(report))
        )
        remove = _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert remove
        assert remove[0].certainty.value == "HIGH"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unattributed_staging_cannot_be_removed(tmp_path: Path) -> None:
    container, view, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _execute(container, plan, master, reference)
        (reference / ".gipler-publish-orphan.tmp").write_text(
            "orphan", encoding="utf-8"
        )
        intent_id = _latest_intent(tmp_path / "evidence.sqlite")
        recovery_plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not _admissible(
            recovery_plan, RecoveryActionType.REMOVE_STAGING
        )
        keep = _admissible(recovery_plan, RecoveryActionType.KEEP_ARTIFACT)
        assert any(
            "orphan" in item.target for item in keep
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_previous_content_missing_from_disk_is_unique_and_kept(
    tmp_path: Path,
) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    try:
        intent_id = _new_intent(container, view, "replace.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.record_phase(intent_id, "ARTIFACT_RESERVED", {
            "artifact_name": ".gipler-publish-unique.tmp",
            "artifact_role": "PREVIOUS_CONTENT",
            "artifact_expected_hash": "a" * 64,
            "artifact_staging_hash": "b" * 64,
            "artifact_identity": {},
            "association_state": "RESERVED",
            "publication_reached": False,
        })
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_incomplete_evidence_yields_manual_review(tmp_path: Path, monkeypatch) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        import gipler_engine.infrastructure.persistence.evidence_reader as reader

        def unavailable(*_args, **_kwargs):
            raise reader._SnapshotUnavailable("simulated unavailable journal")

        monkeypatch.setattr(reader, "_copy_consistent", unavailable)
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert _admissible(plan, RecoveryActionType.MANUAL_REVIEW)
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_old_journal_plan_has_no_destructive_actions(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        (reference / "new.txt").write_text("new", encoding="utf-8")
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.complete(
            intent_id, ItemResultStatus.SUCCEEDED,
            {"published": True, "verified": True},
        )
        plan = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
        assert _admissible(plan, RecoveryActionType.NO_ACTION)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_plan_becomes_obsolete_after_physical_change(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        query = _rquery(view, master, reference, intent_id=_intent(report))
        plan = container.facade.plan_recovery_actions(query)
        assert plan.state is RecoveryPlanState.PROPOSED
        (reference / "replace.txt").write_text("external", encoding="utf-8")
        validated = container.facade.validate_recovery_action_plan(plan, query)
        assert validated.state is RecoveryPlanState.OBSOLETE
        assert validated.plan_id == plan.plan_id
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_planning_is_read_only(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        query = _rquery(view, master, reference, intent_id=_intent(report))
        before = _snapshot(tmp_path)
        plan = container.facade.plan_recovery_actions(query)
        container.facade.validate_recovery_action_plan(plan, query)
        after = _snapshot(tmp_path)
        assert before == after
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_plan_after_restart(tmp_path: Path) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    evidence = tmp_path / "evidence.sqlite"
    intent_id = _intent(report)
    try:
        original = container.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = build_engine(
        str(tmp_path / "config"), str(evidence), view.workspace_id
    )
    try:
        restored = restarted.facade.plan_recovery_actions(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert restored.plan_id == original.plan_id
        assert _admissible(restored, RecoveryActionType.MANUAL_REVIEW)
    finally:
        restarted.shutdown(timeout_seconds=1.0)



def test_workspace_derived_roots_do_not_authorize_destructive_actions(
    tmp_path: Path,
) -> None:
    container, view, master, reference, report = _cleanup_failure_scenario(
        tmp_path, replace=True
    )
    try:
        plan = container.facade.plan_recovery_actions(RecoveryIncidentQuery(
            intent_id=_intent(report),
            workspace_id=view.workspace_id,
        ))
        assert plan.context.verified is True
        assert plan.context.explicit is False
        assert not _admissible(plan, RecoveryActionType.REMOVE_STAGING)
        assert not _admissible(
            plan, RecoveryActionType.RESTORE_PREVIOUS_CONTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)
